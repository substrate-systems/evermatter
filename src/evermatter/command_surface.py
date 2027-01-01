"""Command-surface metadata shared by MCP, REST, and CLI adapters."""

from __future__ import annotations

import functools
import hashlib
import inspect
import json
import logging
import math
import sys
import threading
import time
import types
import typing
import uuid
from collections.abc import Callable, Iterable, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

from anyio import CapacityLimiter, to_thread
from anyio.lowlevel import RunVar
from pydantic import Field, TypeAdapter, ValidationError, WithJsonSchema

from . import (
    activation_result,
    call_spans,
    capabilities,
    fastmcp_types,
    mutation_journal,
    operation_entries,
    recall_delivery,
    request_budget,
    reserved_paths,
    thread_cpu,
    wire_headers,
)
from .call_spans import (  # noqa: F401 - re-exported for existing importers
    pop_call_spans,
    record_span,
    span,
)
from .governance import operations as governance_operations
from .mutation_terminal import ResponseDetail
from .operation_entries import OutcomeVerb

_log = logging.getLogger(__name__)

# Namespaced MCP tools/call metadata is transport state, never a tool argument.
MCP_IDEMPOTENCY_META_KEY = "io.exomem/idempotency_key"

# Signal channel from the synchronous MCP tool wrapper (below, runs in
# FastMCP's anyio threadpool) to `CallTraceMiddleware` (server.py, runs in the
# async request task): a ContextVar set inside the wrapper does NOT propagate
# back to the middleware once the threadpool call returns, so the wrapper
# leaves a bounded, lock-protected breadcrumb here instead, keyed by request
# id. `mcp_request_id()` accepts a client-supplied `x-exomem-request-id`
# verbatim once it is UUIDv4-shaped — that shape is validated, not uniqueness
# — so two concurrent calls can legitimately share one request id. Each
# request id therefore maps to a FIFO list of failures rather than a single
# entry: the middleware pops the oldest one per completed call, so N
# concurrent failing calls sharing an id each get their own failure logged
# instead of the second silently clobbering the first. The middleware pops
# unconditionally (whether or not an entry is present) so nothing can leak
# indefinitely; a TTL sweep and a total-size bound are further independent
# guards in case a pop is ever missed (e.g. a caller that never reaches the
# middleware, such as a direct test harness).
_TOOL_FAILURES_LOCK = threading.Lock()
_TOOL_FAILURES: dict[str, list[dict[str, object]]] = {}
_TOOL_FAILURE_TTL_SECONDS = 300.0
_TOOL_FAILURES_MAX_TOTAL = 1000

# Per-call signal key, defined in `call_spans` so the phase timers and this
# failure breadcrumb key off one token rather than two definitions that must
# agree. Re-exported under the original private name: every reader of this
# module already knows it by that name.
_MCP_CALL_TOKEN = call_spans.MCP_CALL_TOKEN


def _sweep_tool_failures_locked(now: float) -> None:
    empty_keys = []
    for request_id, entries in _TOOL_FAILURES.items():
        entries[:] = [entry for entry in entries if now - entry["at"] <= _TOOL_FAILURE_TTL_SECONDS]
        if not entries:
            empty_keys.append(request_id)
    for request_id in empty_keys:
        _TOOL_FAILURES.pop(request_id, None)


def _evict_oldest_entry_locked() -> None:
    """Drop the globally oldest recorded failure to bound total memory."""
    oldest_key = None
    oldest_at = None
    for request_id, entries in _TOOL_FAILURES.items():
        if entries and (oldest_at is None or entries[0]["at"] < oldest_at):
            oldest_key, oldest_at = request_id, entries[0]["at"]
    if oldest_key is not None:
        entries = _TOOL_FAILURES[oldest_key]
        entries.pop(0)
        if not entries:
            _TOOL_FAILURES.pop(oldest_key, None)


def _record_tool_failure(request_id: str, code: str, refusal_holder: dict[str, object] | None = None) -> None:
    try:
        now = time.monotonic()
        with _TOOL_FAILURES_LOCK:
            _sweep_tool_failures_locked(now)
            total = sum(len(entries) for entries in _TOOL_FAILURES.values())
            if total >= _TOOL_FAILURES_MAX_TOTAL:
                _evict_oldest_entry_locked()
            entry: dict[str, object] = {"code": code, "at": now}
            if refusal_holder:
                # What held the store, for the ledger row of this refused call (`mutation_journal.refusal_holder`).
                entry["refusal_holder"] = refusal_holder
            _TOOL_FAILURES.setdefault(request_id, []).append(entry)
    except Exception:  # noqa: BLE001 - the signal channel must never break a tool call
        pass


def pop_tool_failure(request_id: str) -> dict[str, object] | None:
    """Pop and return the OLDEST recorded failure for `request_id`, if any.

    FIFO per request id: two concurrent calls sharing a (client-supplied)
    request id each pop their own failure in the order they were recorded.
    Unconditional: call this exactly once per completed MCP call regardless
    of outcome, so a call that never failed simply pops `None`.
    """
    try:
        with _TOOL_FAILURES_LOCK:
            _sweep_tool_failures_locked(time.monotonic())
            entries = _TOOL_FAILURES.get(request_id)
            if not entries:
                return None
            entry = entries.pop(0)
            if not entries:
                _TOOL_FAILURES.pop(request_id, None)
            return entry
    except Exception:  # noqa: BLE001 - the signal channel must never break a tool call
        return None


def _scope_kind(retry_scope: str | None) -> str:
    """A content-free descriptor of the caller identity kind, never the value."""
    if not retry_scope:
        return "none"
    return retry_scope.split(":", 1)[0]


def _retry_scope_hash(retry_scope: str | None) -> str | None:
    """A short, stable correlation hash for `retry_scope` — never the value.

    `retry_scope` is already itself a privacy-safe hash-based identifier
    (e.g. `bearer:<sha256>`), so this is a hash-of-a-hash purely to give log
    readers a short, consistent token for spotting repeated retries of the
    same (tool, scope) pair without re-deriving or exposing the identity.
    """
    if not retry_scope:
        return None
    return hashlib.sha256(retry_scope.encode("utf-8")).hexdigest()[:16]


_RECEIPT_WORKERS = RunVar[CapacityLimiter]("exomem_receipt_workers")


async def run_exact_receipt_work(operation: Callable[..., typing.Any], /, *args, **kwargs) -> typing.Any:
    """Keep signed receipt proofs and leaf execution out of the normal request pool."""
    from .write_intake_access import _ISSUER_RELEASE_CAPACITY

    limiter = _RECEIPT_WORKERS.get(None)
    if limiter is None:
        limiter = CapacityLimiter(_ISSUER_RELEASE_CAPACITY)
        _RECEIPT_WORKERS.set(limiter)
    return await to_thread.run_sync(functools.partial(operation, *args, **kwargs), limiter=limiter)


def exact_receipt_worker_tool(bound: Callable[..., typing.Any]) -> Callable[..., typing.Any]:
    """Keep the registered tool's schema and bound body while selecting its worker."""
    @functools.wraps(bound)
    async def run(**arguments):
        from .write_intake import preparing_reference

        if preparing_reference():
            return await run_exact_receipt_work(bound, **arguments)
        return await to_thread.run_sync(functools.partial(bound, **arguments))

    # Python 3.14 wraps copies __annotate__, while bind_vault publishes resolved
    # annotations explicitly for FastMCP's schema adapter.
    run.__annotations__ = dict(bound.__annotations__)
    return run


def _emit_tool_diagnostics(record: Callable, /, *args, **kwargs) -> None:
    from .write_intake import preparing_reference, receipt_diagnostics_deferred

    if preparing_reference() or receipt_diagnostics_deferred():
        from .governance.authorization_transport import submit_exact_observation

        submit_exact_observation(functools.partial(record, *args, **kwargs))
    else:
        record(*args, **kwargs)


def _log_tool_failure(
    *,
    tool: str,
    request_id: str,
    code: str,
    duration_ms: float | None,
    message: str,
    retry_scope: str | None = None,
    record_breadcrumb: bool = True,
    refusal_holder: dict[str, object] | None = None,
) -> None:
    from .write_intake import preparing_reference

    if preparing_reference():
        return

    def record() -> None:
        try:
            from . import metrics
            from .log_events import log_event

            log_event(
                _log,
                logging.WARNING,
                "tool_failure",
                fields={
                    "tool": tool,
                    "request_id": request_id,
                    "code": code,
                    "duration_ms": duration_ms,
                    "scope": _scope_kind(retry_scope),
                    "retry_scope_hash": _retry_scope_hash(retry_scope),
                },
                content={"message": str(message)[:300]},
            )
            metrics.inc_counter("evermatter_tool_calls_total", {"tool": tool, "outcome": "failure"})
            metrics.inc_counter("evermatter_tool_failures_total", {"tool": tool, "code": code})
            if duration_ms is not None:
                metrics.observe_duration_ms("evermatter_tool_duration_ms", duration_ms, {"tool": tool})
        except Exception:  # noqa: BLE001 - observability must never break a tool call
            pass

    _emit_tool_diagnostics(record)
    if record_breadcrumb:
        _record_tool_failure(_MCP_CALL_TOKEN.get() or request_id, code, refusal_holder)


def _log_tool_success(
    *, tool: str, duration_ms: float, retry_scope: str | None = None
) -> None:
    """Count a successful MCP tool call. Exactly one of `_log_tool_success`
    or `_log_tool_failure` runs per call, both from this same wrapper, so a
    call is counted exactly once."""
    from .write_intake import preparing_reference

    if preparing_reference():
        return

    def record() -> None:
        try:
            from . import metrics
            from .log_events import log_event

            log_event(
                _log,
                logging.DEBUG,
                "tool_success",
                fields={
                    "tool": tool,
                    "duration_ms": duration_ms,
                    "retry_scope_hash": _retry_scope_hash(retry_scope),
                },
            )
            metrics.inc_counter("evermatter_tool_calls_total", {"tool": tool, "outcome": "success"})
            metrics.observe_duration_ms("evermatter_tool_duration_ms", duration_ms, {"tool": tool})
        except Exception:  # noqa: BLE001 - observability must never break a tool call
            pass

    _emit_tool_diagnostics(record)

# Text-write ops -> the argument field(s) whose value must not be a base64 binary
# blob. The model pays for those characters as output tokens before the request
# arrives, so they are rejected at every write boundary (MCP middleware + REST
# coercion) and the caller is pointed at /upload.
GUARDED_WRITE_FIELDS: dict[str, tuple[str, ...]] = {
    "add": ("content",),
    "note": ("content",),
    "edit": ("new_body", "new_string"),
    "replace": ("content",),
    "create_file": ("content",),
    "append_to_file": ("content",),
    "preserve": ("content",),
    "remember": ("content",),
    "capture_source": ("content",),
    "preserve_evidence": ("content",),
    "edit_memory": ("new_body", "new_string"),
    "observe_memory": ("content",),
    "replace_memory": ("content",),
    "manage_memory_file": ("content",),
    "record_memory": ("manifest_text", "body"),
    "plan_memory": ("manifest_text", "body"),
    "episode_memory": ("subject", "summary"),
}


_MCP_ACTIVATION_RESULT: ContextVar[activation_result.Observation | None] = ContextVar(
    "exomem_mcp_activation_result", default=None
)


def current_activation_result() -> activation_result.Observation | None:
    return _MCP_ACTIVATION_RESULT.get()


_MCP_REQUEST_ID: ContextVar[str | None] = ContextVar(
    "exomem_mcp_request_id", default=None
)


def governance_tool_is_destructive(
    registry: Mapping[str, governance_operations.OperationSpec] = governance_operations.OPERATION_SPECS,
) -> bool:
    """Whether any registered governance operation overwrites policy state."""
    return any(
        spec.destructive or any(variant.destructive for variant in spec.variants)
        for spec in registry.values()
    )


# Write ops whose mutation OVERWRITES or REMOVES existing vault content, as opposed
# to purely additive writes (add / note / create_file / append_to_file / link /
# preserve / recover_from_trash / reconcile). Drives the MCP `destructiveHint` so a
# cautious client does not badge an append as destructive.
DESTRUCTIVE_OPS: frozenset[str] = frozenset(
    {
        "edit",
        "replace",
        "delete",
        "move_file",
        "audit_fix",
        "edit_memory",
        "observe_memory",
        "replace_memory",
        "supersede_guarded_note",
        "manage_memory_file",
        "maintain_memory",
        "schema_memory",
        "configure_memory",
        "record_memory",
        "plan_memory",
        "episode_memory",
        "adoption_studio",
        # Discards staged originals and pauses assistants: both are irreversible
        # for the owner, so a client must prompt before it runs the tool.
        "transfer_memory",
        *({"govern_memory"} if governance_tool_is_destructive() else set()),
    }
)

#: Who executes a command's work. `cell` is every command that runs in the vault's
#: own process. `control_plane` marks a command the Cloud gateway serves from the
#: control plane: a cell lists it so one registry feeds schemas, annotations and
#: budgets, and refuses a call that reaches it. A closed protocol set, not vocabulary.
EXECUTORS: tuple[str, ...] = ("cell", "control_plane")

#: Where a product command is listed. `primary` and `advanced` order an agent's listings;
#: `service` marks a calling system's protocol command that no agent listing names
#: (`Command.agent_listed`). A closed set that this module implements, not vocabulary.
PRODUCT_SURFACES: tuple[str, ...] = ("primary", "advanced", "service")  # nosemgrep: ep-word-set -- closed listing tiers.

# These operations fetch caller-supplied temporary HTTPS artifact handles.
# A URL recorded only as source provenance does not make a tool open-world.
OPEN_WORLD_OPS: frozenset[str] = frozenset({"capture_source", "preserve_artifacts"})
#: Reads that search a public site. They fetch no handle of the caller, so the busy rules of the set above leave them alone.
# nosemgrep: ep-word-set -- operation names of this module's own protocol, not vocabulary.
PUBLIC_SITE_READS: frozenset[str] = frozenset({"search_public_transcripts", "read_public_page"})


def mcp_tool_annotations(
    name: str, *, read_only: bool, open_world: bool = False, idempotent: bool = False,
    public_title: str | None = None,
) -> fastmcp_types.ToolAnnotations:
    """Discovery hints for the whole tool; invocation authorization stays separate."""
    return fastmcp_types.ToolAnnotations(
        title=public_title or name.replace("_", " ").title(),
        readOnlyHint=read_only,
        destructiveHint=False if read_only else (name in DESTRUCTIVE_OPS),
        idempotentHint=idempotent,
        openWorldHint=open_world,
    )


@dataclass(frozen=True)
class Param:
    """One operation parameter, surface-agnostic."""

    name: str
    type: str = "str"
    required: bool = False
    help: str = ""
    cli_positional: bool = False
    choices: tuple[str, ...] = ()
    schema: Mapping[str, typing.Any] | None = field(default=None, compare=False, hash=False)
    schema_description: str = field(default="", compare=False, hash=False)
    schema_default: object = field(
        default=inspect.Parameter.empty, compare=False, hash=False
    )


@dataclass(frozen=True)
class ArgumentRules:
    """A grouped command's own argument checks, shared by every spelling of the command."""

    #: Raises the command's refusal unless `arguments` suit the selected action.
    validate: Callable[[object, Mapping[str, typing.Any]], None]
    #: Raises the command's refusal with `detail` as its explanation.
    refuse: Callable[[str], typing.NoReturn]


@dataclass(frozen=True)
class Command:
    name: str
    leaf: Callable
    params: tuple[Param, ...]
    surfaces: frozenset
    tier: int = 1
    cli_writes: bool = False
    needs_schema: bool = False
    description: str = ""
    product_surface: str = "advanced"
    product_actions: tuple[str, ...] = ()
    first_run_safe: bool = False
    routes: tuple[str, ...] = ()
    response_detail: ResponseDetail | None = None
    path_roles: tuple[reserved_paths.PathRole, ...] = ()
    #: A direct read whose refusals a restricted caller receives no sooner than
    #: `projection_timing.RESTRICTED_REFUSAL_FLOOR_MS` after dispatch.
    restricted_refusal_floor: bool = False
    mcp_meta: Mapping[str, tuple[str, ...]] = field(
        default_factory=lambda: types.MappingProxyType({}), hash=False
    )
    mcp_annotation_pin: Mapping[str, object] | None = field(
        default=None, compare=False, hash=False
    )
    preferred_name: str | None = None
    public_title: str | None = None
    executor: str = "cell"
    #: Public MCP tool spellings that split this command's selector across tools.
    #: Each rendering resolves back to this command before authorization.
    renderings: tuple[operation_entries.Rendering, ...] = field(
        default=(), compare=False, hash=False
    )
    #: The command's own argument rules, which every spelling of it shares.
    argument_rules: ArgumentRules | None = field(default=None, compare=False, hash=False)
    #: What a completed write reports, so the user-facing summary says "Deleted" and not "Saved".
    #: A write declares one; a grouped command declares it on each operation row instead, and a
    #: read declares none. A write that declares none gets no summary.
    outcome_verb: OutcomeVerb | None = None
    #: Over MCP the reply names each page it reports by `title` and short `id`, not by vault path,
    #: because every page parameter takes those. A command whose subject is a file keeps `path`:
    #: a file tool takes no title or id.
    names_pages: bool = False
    #: A save the serving process queues durably instead of refusing while the mutation boundary
    #: stays busy (`write_intake`). Only knowledge saves declare it: a job, an upload, a protocol
    #: step or a credential must not run later than its caller expects. Within a declaring command,
    #: `commands.busy_intake_applies` decides per operation (`OperationEntry.queues_when_busy`).
    busy_intake: bool = False
    #: A command with a write that the intake receipts when its outcome is unconfirmed, without queueing it when the
    #: boundary is busy (`OperationEntry.receipted`). The rows declare it; `commands.receipted_intake_applies` decides
    #: per operation.
    receipted_intake: bool = False
    #: A queueable save (`busy_intake`) that can set any frontmatter field of an existing page it names,
    #: a collection manifest's declared fields included. Queued, it can change what a collection declares
    #: before a later save replays, so `commands.declared_refusal_before_queueing` refuses no declared value
    #: and no added link behind it (a page's status can change what the relation barrier judges). A save that writes only fixed fields of its own,
    #: such as a supersession's `status` and `superseded_by`, leaves it unset.
    sets_any_frontmatter_field: bool = False
    #: A queueable save that only changes pages that already exist and never makes a missing page appear. A check
    #: that refuses a page the vault lacks (`commands.declared_refusal_before_queueing`) can then hold behind it.
    creates_no_page: bool = False
    #: A save that takes an `upload` declaration. With one it issues a single-use ticket instead of writing, so the
    #: writer lease never replays its reply to another call (`writer_lease._replay_route`).
    takes_upload: bool = False
    #: Resolve read-only handles before writer admission; the leaf revalidates the bound guards.
    prepare_arguments: Callable[..., dict[str, typing.Any]] | None = field(
        default=None, compare=False, hash=False
    )
    #: The read that the write needs and that grows with the vault, `(vault_root, kwargs)`: a key
    #: and the read (`request_side.LookUp`), or None. The thread that sends the write runs it
    #: (`request_side.before_sending`).
    look_up_first: Callable[..., tuple[typing.Any, Callable[[], typing.Any]] | None] | None = field(
        default=None, compare=False, hash=False
    )
    #: Admit the call's target, `(vault_root, kwargs)`, before the dispatcher's key replay, so a replay never
    #: answers for a page the caller may not write or see. It refuses by raising; it writes nothing.
    admit_before_replay: Callable[..., None] | None = field(default=None, compare=False, hash=False)
    #: The reply is exactly the leaf's own fields, a closed service contract. The writer keeps its graph and advice
    #: state in the stored terminal, not in the reply, and the caller chooses no detail level.
    leaf_reply: bool = False
    #: Rebuild a `leaf_reply` reply from the vault, `(vault_root, kwargs)`, for a commit whose writer kept only its
    #: portable receipt, which holds no leaf content. It writes nothing. None, or a failure, leaves the reply
    #: lost, and the caller hears that the save is stored.
    recover_reply: Callable[..., Mapping[str, typing.Any] | None] | None = field(default=None, compare=False, hash=False)

    def __post_init__(self) -> None:
        if self.renderings and self.argument_rules is None:
            raise ValueError(f"a command with renderings needs argument rules: {self.name}")
        if self.executor not in EXECUTORS:
            raise ValueError(f"unknown command executor {self.executor!r}: {self.name}")
        if self.product_surface not in PRODUCT_SURFACES:  # nosemgrep: ep-word-membership -- closed listing tiers.
            raise ValueError(f"unknown product surface {self.product_surface!r}: {self.name}")

    @property
    def agent_listed(self) -> bool:
        """False for a service command: a calling system's protocol step that no agent listing names.

        The command stays callable on every surface that serves it, and the service discovery
        route still reports its features; only the listings that teach an agent omit it.
        """
        return self.product_surface != "service"

    @property
    def cloud_only(self) -> bool:
        """True when only a Cloud surface lists the command.

        A control-plane command has no meaning where no control plane serves it, so the
        executor alone declares the Cloud-only listing; there is no second flag to drift.
        """
        return self.executor == "control_plane"

    @property
    def public_name(self) -> str:
        """Preferred discovery spelling; ``name`` remains the execution identity."""
        return self.preferred_name or self.name

    @property
    def callable_names(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self.public_name, self.name)))

    @property
    def doc(self) -> str:
        """The full description Claude reads — the leaf's own docstring."""
        return self.description or (self.leaf.__doc__ or "")

    @property
    def guarded_fields(self) -> tuple[str, ...]:
        """Text fields whose value must not be a base64 binary blob."""
        return GUARDED_WRITE_FIELDS.get(self.name, ())

    @property
    def read_only(self) -> bool:
        """True for non-mutating ops (search / get / list)."""
        return not self.cli_writes

    @property
    def mcp_annotations(self) -> fastmcp_types.ToolAnnotations:
        """MCP behaviour hints for this command's generated tool."""
        if self.mcp_annotation_pin is not None:
            return fastmcp_types.ToolAnnotations(**dict(self.mcp_annotation_pin))
        return mcp_tool_annotations(
            self.name, read_only=self.read_only, open_world=self.name in OPEN_WORLD_OPS | PUBLIC_SITE_READS,
            public_title=self.public_title or self.public_name.replace("_", " ").title(),
        )


def outcome_verb_of(command: object, arguments: Mapping[str, typing.Any]) -> OutcomeVerb | None:
    """The verb a completed call of `command` reports, or None when the write declares none."""
    operations = operation_entries.OPERATIONS.get(getattr(command, "name", ""))
    if operations is not None:
        return operations.outcome_verb(arguments.get(operations.selector), arguments)
    return getattr(command, "outcome_verb", None)


def gateway_required_error(name: str):
    """The refusal for a control-plane command that reached a cell.

    Shared by the wrapper and the leaf, so the direct-call envelope has one text.
    """
    from .cli_ops import OpError

    return OpError(
        "CLOUD_GATEWAY_REQUIRED",
        f"`{name}` runs on the Evermatter Cloud control plane, and this call did not pass "
        "through a gateway that serves it. Nothing was read or changed.",
        "Call it through your Evermatter Cloud connector; if the error persists, the "
        "operator has not enabled transfer tools, so use Home to import or export.",
    )


def resolve_command(name: str, commands: Iterable[Command]) -> Command | None:
    """Resolve either spelling only within the adapter's already-filtered registry."""
    return next((command for command in commands if name in command.callable_names), None)


ToolShape = operation_entries.ToolShape
TOOL_SHAPES = operation_entries.TOOL_SHAPES
DEFAULT_TOOL_SHAPE = operation_entries.DEFAULT_TOOL_SHAPE


def listed_names(command: Command, shape: str) -> tuple[str, ...]:
    """The names MCP discovery lists for a command on a surface of this shape.

    On the `public` shape these are the typed tools and doors that carry the command; on the
    `grouped` shape the command is listed under its public name. A service command lists none.
    """
    if not command.agent_listed:
        return ()
    if shape == "public":
        return operation_entries.listed_tools(command.name, shape)
    return (command.public_name,)


class UnresolvedInvocation(LookupError):
    """A public tool name that neither a command spelling nor a rendering resolves."""


def find_rendering(
    public_name: str, commands: Iterable[Command], *, shape: str = DEFAULT_TOOL_SHAPE,
    kind: object = None,
) -> tuple[Command, operation_entries.Rendering] | None:
    """The command and rendering that `public_name` spells, when this shape lists renderings."""
    if shape == "grouped":
        return None
    for command in commands:
        for rendering in command.renderings:
            if rendering.name == public_name and (kind is None or kind in rendering.kinds):
                return command, rendering
    return None


def resolve_invocation(
    public_name: str,
    arguments: Mapping[str, typing.Any],
    commands: Iterable[Command],
    *,
    shape: str = DEFAULT_TOOL_SHAPE,
    passthrough: frozenset[str] = frozenset(),
    strict: bool = True,
    subject: str | None = None,
    sibling: str | None = None,
    operation_label: str | None = None,
) -> tuple[Command, dict[str, typing.Any]]:
    """Resolve one public call to its command and the arguments a direct call would carry.

    A command spelling resolves to itself with its arguments untouched. A rendering
    resolves to its grouped command with the selector and fields flattened, after the
    command's own argument rules accept them for the variant this rendering carries
    and each value has the type the grouped command publishes for it.
    The caller then dispatches the command exactly as if it had been called directly.
    `passthrough` names transport-owned top-level keys that cross untouched. `strict`
    is the server's `strict_input_validation`, which FastMCP applies to the grouped call.
    `subject` is how a type refusal names the call, for a caller whose tool is not the rendering.
    `sibling` is the tool that such a caller sends the operation's other side to, which a wrong-side refusal names.
    `operation_label` is the public operation name that caller gave, when it differs from the rendering's kind.

    Raises the command's own refusal for arguments the rendering does not carry, and
    `UnresolvedInvocation` for a name nothing resolves: a name that routes no call
    must fail closed rather than reach a default.
    """
    commands = tuple(commands)
    command = resolve_command(public_name, commands)
    nested = isinstance(arguments.get("operation"), Mapping)
    found = find_rendering(public_name, commands, shape=shape)
    if command is not None and (found is None or not nested and "operation" not in arguments):
        return command, dict(arguments)
    # A grouped selector remains a scalar. Its explicit scalar spelling is compatibility.
    if command is not None and found is not None and not nested and any(
        rendering.selector == "operation" for rendering in command.renderings
    ) and isinstance(arguments.get("operation"), str):
        return command, dict(arguments)
    if found is None:
        raise UnresolvedInvocation(public_name)
    from .cli_ops import OpError

    operation = arguments.get("operation")
    kind = operation.get("kind") if isinstance(operation, Mapping) else None
    selected = find_rendering(public_name, commands, shape=shape, kind=kind) if isinstance(kind, str) else None
    if selected is None and isinstance(kind, str):
        # A known sibling operation keeps its target and its wrong-tool refusal.
        siblings = [(command, rendering) for command in commands for rendering in command.renderings
                    if rendering.name == public_name
                    and any(kind in other.kinds for other in command.renderings)]
        if len(siblings) == 1:
            selected = siblings[0]
    if selected is None:
        contributors = [(command, rendering) for command in commands for rendering in command.renderings
                        if rendering.name == public_name]
        if len(contributors) == 1:
            # One source owns the refusal format, but an invalid kind still owns no execution target.
            contributors[0][0].argument_rules.refuse(f"{subject or public_name} needs a valid operation.kind")
        raise OpError("INVALID_OPERATION", f"{subject or public_name} needs a valid operation.kind")
    command, rendering = selected
    rules = command.argument_rules
    if rules is None:
        raise UnresolvedInvocation(public_name)
    carried, tool_arguments, parsed = _split_rendered_call(rendering, arguments, passthrough)
    # Authorization needs the selected route even when its business fields are invalid.
    flat = dict(carried)
    if isinstance(operation, Mapping):
        flat.update({key: value for key, value in operation.items()
                     if key in {"scope", "session_action", "backfill_action"}})
    if rendering.selector:
        entry = next((variant for other in command.renderings for variant in other.variants
                      if variant.kind == kind), None)
        if entry is not None:
            flat[rendering.selector] = entry.action
            for constraint in entry.constraints:
                if len(constraint.path) == 1 and constraint.path[0] in {
                    "scope", "session_action", "backfill_action",
                }:
                    flat.setdefault(constraint.path[0], constraint.value)
    try:
        return _resolve_rendered(command, rendering, arguments, carried, tool_arguments,
                                 parsed, strict=strict, subject=subject, sibling=sibling,
                                 operation_label=operation_label)
    except OpError as error:
        error.command = command
        error.arguments = flat
        error.rendering = rendering
        # The operation's own fields, for a refusal that the arguments alone cannot decide.
        error.operation_fields = dict(parsed[1]) if parsed is not None else {}
        raise


_MISSING_ARGUMENT = object()


def _argument_path_value(arguments: Mapping[str, typing.Any], path: tuple[str, ...]) -> object:
    current: object = arguments
    for part in path:
        if not isinstance(current, Mapping) or part not in current:
            return _MISSING_ARGUMENT
        current = current[part]
    return current


def _json_literal(value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return text if len(text) <= 80 else text[:77] + "..."


def _join_clauses(parts: list[str]) -> str:
    if len(parts) <= 2:
        return " and ".join(parts)
    return ", ".join(parts[:-1]) + ", and " + parts[-1]


def _selection_guidance(rendering, kind: str, fields: Mapping[str, typing.Any]) -> tuple[str, str] | None:
    """The current constraint state and the change that admits this rendering's nearest variant."""
    variants = [variant for variant in rendering.variants if variant.kind == kind]
    if not variants:
        return None

    def failed_constraints(variant) -> tuple[operation_entries.LiteralConstraint, ...]:
        return tuple(constraint for constraint in variant.constraints if not constraint.matches(fields))

    variant = min(variants, key=lambda item: len(failed_constraints(item)))
    failed = failed_constraints(variant)
    if not failed:
        return None
    aliases = {leaf: wire for wire, leaf in rendering.field_aliases}
    states = []
    changes = []
    for constraint in failed:
        wire_path = (aliases.get(constraint.path[0], constraint.path[0]), *constraint.path[1:])
        path_text = ".".join(wire_path)
        constraint_text = _json_literal(constraint.value)
        current = _argument_path_value(fields, constraint.path)
        if current is _MISSING_ARGUMENT:
            required = "" if constraint.value is None else f"={constraint_text}"
            states.append(f"without {path_text}{required}")
        elif current is None or isinstance(current, (bool, int, float, str)):
            states.append(f"with {path_text}={_json_literal(current)}")
        else:
            states.append(f"with {path_text} set")
        if constraint.allow_omitted or constraint.implied:
            changes.append(f"leave out {path_text}")
        else:
            changes.append(f"set {path_text}={constraint_text}")
    return _join_clauses(states), _join_clauses(changes)


def _resolve_rendered(command, rendering, arguments, carried, tool_arguments, parsed, *, strict, subject=None,
                      sibling=None, operation_label=None):
    """Validate business fields after the public discriminator selects its command."""
    from .cli_ops import argument_misfit_text

    rules = command.argument_rules
    if parsed is None:
        rules.refuse(f"{subject or rendering.name} takes an operation object and nothing else")
    kind, fields = parsed
    try:
        fields = rendering.leaf_fields(kind, fields)
    except ValueError as error:
        rules.refuse(str(error))
    label = operation_entries.OPERATION_KIND
    variant = rendering.variant_for(kind, fields)
    if variant is None:
        other_side = next((other for other in command.renderings
                           if other is not rendering and other.variant_for(kind, fields) is not None), None)
        if other_side is not None:
            # The caller's own other tool when it named one; else the tool that serves the other side on this
            # surface, and a grouped call names the rendering.
            to = sibling or ("/".join(capabilities.active_tools(command.name, other_side.effect))
                             if capabilities.current_tool_shape() != "grouped" else "") or other_side.name
            guidance = _selection_guidance(rendering, kind, fields)
            kind_text = operation_label or kind
            if guidance is None:
                rules.refuse(f"{kind_text} is not a {rendering.effect} operation: send it to {to}")
            state, change = guidance
            rules.refuse(
                f"{kind_text} {state} is a {other_side.effect} operation: send it to {to}, or {change} here instead."
            )
        if hint := rendering.constraint_hint(kind):
            rules.refuse(hint)
        rules.refuse(f"{subject or rendering.name} takes {label} as one of: {', '.join(rendering.kinds)}")
    fields = rendering.selected_arguments(variant, fields)
    fields.pop(rendering.selector, None)
    rules.validate(variant.action, fields)
    unexpected = {key for key in set(fields) - variant.fields if fields[key] is not None}
    missing = operation_entries.missing_boundary_fields(variant.action, variant.required, fields)
    if unexpected or missing:
        rules.refuse(argument_misfit_text(kind, unexpected, missing, variant.fields, variant.required))
    wrong = _type_errors(command, {**fields, **tool_arguments}, skip=rendering.selector, strict=strict)
    if wrong:
        # FastMCP's own error for the grouped call would name a tool the host cannot call.
        rules.refuse(f"wrong type in {subject or f'{rendering.name} {kind}'}: {'; '.join(wrong)}")
    # The selector goes last: a field spelt like it must not replace the variant's action.
    return command, {**fields, **tool_arguments, **carried,
                     **({rendering.selector: variant.action} if rendering.selector else {})}


def _split_rendered_call(
    rendering: operation_entries.Rendering,
    arguments: Mapping[str, typing.Any],
    passthrough: frozenset[str],
) -> tuple[dict[str, typing.Any], dict[str, typing.Any], tuple[object, dict[str, typing.Any]] | None]:
    """A rendered call's transport keys, its tool-level arguments and its parsed operation."""
    carried = {key: value for key, value in arguments.items() if key in passthrough}
    body = {key: value for key, value in arguments.items() if key not in passthrough}
    tool_arguments = rendering.take_tool_arguments(body)
    return carried, tool_arguments, operation_entries.split_operation(body)


def rendered_call_writes(
    command: Command,
    rendering: operation_entries.Rendering,
    arguments: Mapping[str, typing.Any],
    *,
    passthrough: frozenset[str] = frozenset(),
) -> bool:
    """Whether the grouped call that a rendered call spells would take the writer lease.

    A refused rendered call never reaches the lease, but the grouped command's write
    refusal carries the lease's ids, so the refusal answers with the same keys. An
    operation that does not parse classifies as a grouped call without a selector.
    """
    from .commands import invocation_is_read_only
    from .governance.egress import SelectorCoverageError

    _, _, parsed = _split_rendered_call(rendering, arguments, passthrough)
    flat = {}
    if parsed is not None:
        try:
            flat = rendering.leaf_fields(parsed[0], parsed[1])
            variant = next((v for v in rendering.variants if v.kind == parsed[0]), None)
            if rendering.selector:
                flat[rendering.selector] = variant.action if variant is not None else parsed[0]
        except ValueError:
            # A conflicting alias never reaches dispatch; classify the refusal conservatively.
            return True
    try:
        return not invocation_is_read_only(command, flat)
    except SelectorCoverageError:
        # The dispatcher treats an uncovered selector as a write; so does the refusal.
        return True


@functools.cache
def _published_annotations(command: Command) -> Mapping[str, object]:
    """Each parameter's annotation as `bind_vault` publishes it for the grouped command."""
    _, published, _ = _published_parameters(
        command.leaf, 0, description=command.doc, command=command
    )
    return types.MappingProxyType({parameter.name: parameter.annotation for parameter in published})


@functools.cache
def _argument_adapter(command: Command, name: str) -> TypeAdapter:
    return TypeAdapter(_published_annotations(command)[name])


#: The most argument problems one refusal lists.
_MAX_TYPE_ERRORS = 8


def _type_errors(
    command: Command, values: Mapping[str, typing.Any], *, skip: str, strict: bool
) -> list[str]:
    """`field: reason` for each value FastMCP would reject on the grouped call, input withheld."""
    annotations = _published_annotations(command)
    wrong = []
    for name, value in values.items():
        if name == skip or annotations.get(name, inspect.Parameter.empty) is inspect.Parameter.empty:
            continue
        try:
            _argument_adapter(command, name).validate_python(value, strict=strict)
        except ValidationError as error:
            problems = error.errors(include_url=False)
            # Every missing field at once, so one retry supplies them all. "missing" is pydantic's documented
            # error type; other problems keep only the first, since a union reports one per member it tried.
            shown = [problems[0], *(problem for problem in problems[1:] if problem["type"] == "missing")]
            for problem in shown[:_MAX_TYPE_ERRORS]:
                where = ".".join(str(part) for part in (name, *problem["loc"]))
                wrong.append(f"{where}: {problem['msg']}")
    return wrong


_MCP_RENDERING: ContextVar[str | None] = ContextVar("exomem_mcp_rendering", default=None)
_MCP_RENDERING_REFUSAL: ContextVar[BaseException | None] = ContextVar(
    "exomem_mcp_rendering_refusal", default=None
)
_MCP_RENDERING_REFUSAL_WRITES: ContextVar[bool] = ContextVar(
    "exomem_mcp_rendering_refusal_writes", default=False
)


@contextmanager
def rendering_scope(name: str, refusal: BaseException | None = None, *, writes: bool = False):
    """Carry the public spelling of one rendered call to the middleware inside the rewrite.

    The rewrite hands FastMCP the grouped command's name, so tracing would otherwise lose
    which tool the client called. `refusal` is the grouped command's refusal for a call
    whose operation the rendering does not carry; the innermost middleware answers with it.
    `writes` says whether the grouped call it spells would take the writer lease.
    """
    rendering_reset = _MCP_RENDERING.set(name)
    refusal_reset = _MCP_RENDERING_REFUSAL.set(refusal)
    writes_reset = _MCP_RENDERING_REFUSAL_WRITES.set(writes)
    try:
        yield
    finally:
        _MCP_RENDERING_REFUSAL_WRITES.reset(writes_reset)
        _MCP_RENDERING_REFUSAL.reset(refusal_reset)
        _MCP_RENDERING.reset(rendering_reset)


def current_rendering() -> str | None:
    """The rendering the client called for this request, or None for a direct call."""
    return _MCP_RENDERING.get()


def serves_no_rendered() -> bool:
    """True on the MCP `query_records` seam, the one surface that never serves `rendered`."""
    return current_rendering() == "query_records"


def pending_rendering_refusal() -> BaseException | None:
    """The refusal that translation recorded for this request, if it refused."""
    return _MCP_RENDERING_REFUSAL.get()


def pending_rendering_refusal_writes() -> bool:
    """Whether the refused rendered call spells a grouped call that takes the writer lease."""
    return _MCP_RENDERING_REFUSAL_WRITES.get()


def rendering_annotations(rendering: operation_entries.Rendering) -> fastmcp_types.ToolAnnotations:
    """Discovery hints for one rendering, from its own variants rather than its command's name."""
    return fastmcp_types.ToolAnnotations(
        title=rendering.title,
        readOnlyHint=rendering.read_only,
        destructiveHint=False if rendering.read_only else rendering.destructive,
        idempotentHint=rendering.idempotent,
        openWorldHint=False,
    )


def _published_parameters(
    leaf: Callable, skip: int, *, description: str | None, command: Command | None
) -> tuple[inspect.Signature, list[inspect.Parameter], dict[str, typing.Any]]:
    """The leaf's signature, the parameters MCP publishes after `skip` injected ones, and its hints."""
    sig = inspect.signature(leaf)
    visible = list(sig.parameters.values())[skip:]

    try:
        resolved = typing.get_type_hints(leaf, include_extras=True)
    except Exception:  # noqa: BLE001 - fall back to inspect's annotations
        resolved = {}

    help_text = parse_args_help(description if description is not None else leaf.__doc__)
    if command is not None:
        help_text.update(
            {
                param.name: param.help
                for param in getattr(command, "params", ())
                if param.help
            }
        )
    visible = [
        p.replace(
            annotation=_annotate_description(
                resolved.get(p.name, p.annotation), help_text.get(p.name, "")
            )
        )
        for p in visible
    ]
    if command is not None:
        visible = [
            _closed_selector(command.name, parameter, resolved, help_text)
            for parameter in visible
        ]
    if command is not None and command.name == "activate_context":
        from .working_set_conversation import public_input_schema

        # Advertise the object, but let the leaf handle connectors that send it as text.
        visible = [
            parameter.replace(
                annotation=typing.Annotated[
                    dict[str, typing.Any] | str | None,
                    WithJsonSchema({"anyOf": [public_input_schema(), {"type": "null"}]}),
                    Field(description=help_text["conversation"]),
                ],
            )
            if parameter.name == "conversation"
            else parameter
            for parameter in visible
        ]
    if command is not None and command.name == "edit_memory":
        from .edit_operations import EditOperation, public_edit_operation_schema

        operation_schema = public_edit_operation_schema()
        operation_help = help_text.get("operation", "")
        if operation_help:
            operation_schema = {**operation_schema, "description": operation_help}
        visible = [
            parameter.replace(
                default=inspect.Parameter.empty,
                annotation=typing.Annotated[
                    EditOperation,
                    WithJsonSchema(operation_schema),
                    Field(description=operation_help),
                ],
            )
            if parameter.name == "operation"
            else parameter
            for parameter in visible
            if parameter.kind is not inspect.Parameter.VAR_KEYWORD
        ]
    default_response_detail = getattr(command, "response_detail", None)
    # A command whose reply is its leaf's own fields has a fixed detail and publishes no argument for it.
    if default_response_detail is not None and not getattr(command, "leaf_reply", False):
        response_detail_help = help_text["response_detail"]
        response_detail = inspect.Parameter(
            "response_detail",
            kind=inspect.Parameter.KEYWORD_ONLY,
            default=default_response_detail,
            annotation=typing.Annotated[
                ResponseDetail,
                Field(description=response_detail_help),
            ],
        )
        insert_at = next(
            (
                index
                for index, parameter in enumerate(visible)
                if parameter.kind is inspect.Parameter.VAR_KEYWORD
            ),
            len(visible),
        )
        visible.insert(insert_at, response_detail)
    return sig, visible, resolved


def agent_refusal_result(
    refusal: dict[str, typing.Any],
    error: BaseException | None,
    command_name: str,
    arguments: dict[str, typing.Any],
    parameters: Iterable[str],
    *,
    write: bool,
    default_detail: str | None = None,
) -> dict[str, typing.Any]:
    """The MCP error result for a refusal: what happened, and the exact retry.

    `default_detail` is the command's own `response_detail` default, which an omitted argument means.
    Every refusal that reaches the MCP surface passes here, so this is where it gains the
    request's service notice.
    """
    from . import agent_refusal, cli_ops, serving_vault
    from .governance import principal as principal_module

    detail = arguments.get("response_detail") or default_detail
    # While the access file cannot be opened every page is hidden, so a refusal is what the owner sees first.
    return with_access_warning(with_service_notice(with_store_block(agent_refusal.reply(
        refusal,
        error if error is not None else ValueError(refusal.get("message")),
        command=command_name,
        called=arguments,
        parameters=set(parameters),
        write=write,
        full=detail == "full",
        envelope=cli_ops.envelope(False, error=dict(refusal)),
    ))), principal_module.effective_principal(), serving_vault.bound_root())


def _published_defaults(visible: Iterable[inspect.Parameter]) -> dict[str, typing.Any]:
    return {p.name: p.default for p in visible if p.default is not inspect.Parameter.empty}


def mcp_call_arguments(command: Command, skip: int, arguments: Mapping[str, typing.Any]) -> dict[str, typing.Any]:
    """The arguments that the bound MCP tool of `command` hands the dispatcher for a call that sets `arguments`.

    FastMCP passes every published default to the bound wrapper, so a call's dispatcher identity includes them.
    `skip` counts the injected arguments, as `bind_vault` does.
    """
    _sig, visible, _hints = _published_parameters(command.leaf, skip, description=None, command=command)
    return {**_published_defaults(visible), **arguments}


def bind_vault(
    leaf: Callable,
    *injected: object,
    name: str | None = None,
    description: str | None = None,
    command: Command | None = None,
    surface_descriptor: capabilities.ActiveSurfaceDescriptor | None = None,
) -> Callable:
    """Return a callable FastMCP introspects exactly like a hand-written wrapper."""
    sig, visible, resolved = _published_parameters(
        leaf, len(injected), description=description, command=command
    )
    # Raw transport consumes credentials before validation; tools advertise task inputs only.
    new_sig = sig.replace(parameters=visible)
    defaults = _published_defaults(visible)

    def set_arguments(kwargs):
        """The arguments the caller set, which the refusal spells its retry from.

        FastMCP passes every default, and a default that the public tool lacks makes the retry unspellable
        for it. A selector stays even at its default, because it names the public tool: the one egress
        registers, and each rendering's (`read_media`'s `media`, `browse_memory`'s `mode`).
        """
        from .governance.egress import selector_for_command

        selectors = {selector_for_command(command.name)} if command is not None else set()
        selectors.update(rendering.selector for rendering in getattr(command, "renderings", ()) if rendering.selector)
        return {
            key: value for key, value in kwargs.items()
            if key in selectors or key not in defaults or value != defaults[key]
        }

    store_fits: list[bool] = []

    def takes_store() -> bool:
        # Computed on the first call, not at bind time: rendering every return schema slows each start.
        if not store_fits:
            store_fits.append(_return_takes_another_key(resolved.get("return")))
        return store_fits[0]

    if injected:
        from . import serving_vault

        # The block reads no store per result: an existing store's id is read here, once, not by the first call.
        serving_vault.warm_vault_id(injected[0])

    @thread_cpu.sampled
    def wrapper(**kwargs):
        from .governance import authorization_request
        from .governance import principal as principal_module

        if kwargs.pop("authorization_session_credential", None) is not None:
            raise authorization_request.AuthorizationContextUnavailable
        principal = principal_module.current_principal()
        if principal is None:
            raise authorization_request.AuthorizationContextUnavailable
        view_refusal: BaseException | None = None
        if command is not None:
            from . import cli_ops

            try:
                view = mcp_read_view()
                if view is not None:
                    _admit_read_view(command, view, injected[0] if injected else None)
                    principal = principal.with_read_view(view)
            except cli_ops.OpError as error:
                view_refusal = error

        context = (
            capabilities.active_surface(surface_descriptor)
            if surface_descriptor is not None
            else nullcontext()
        )
        # Resolve the canonical audience at the MCP boundary, beside the
        # existing `mcp_retry_scope()` identity derivation (design D5). Bound
        # for the whole invocation so every read leaf under it decides against
        # the same principal; stdio resolves to `owner`.
        recalls = command is not None and command.name == "activate_context"
        # Only a compact recall leaves out what does not fit.
        fits = recalls and str(kwargs.get("response_detail") or "compact") == "compact"
        # The fit keeps to the caller's own size. The engine compiles at the safety net whatever the caller asked, so that
        # a small size still answers with the most that was found.
        asked = dict(kwargs)
        compiled: typing.ContextManager[None] = nullcontext()
        if fits:
            from . import working_set

            kwargs = {**kwargs, "max_chars": working_set.MAX_BUDGET_CHARS}
            named = asked.get("max_chars")
            compiled = working_set.named_size(None if named is None else working_set.clamp_budget(named))
        with (context, principal_module.request_scope(principal), principal_module.invocation_scope(),
              recall_delivery.held(recalls) as owed, compiled):
            if command is None:
                return leaf(*injected, **kwargs)
            if view_refusal is not None:
                # Before the call ledger, the writer lease and the leaf: a view this call cannot take reads nothing.
                from .commands import invocation_is_read_only
                from .governance.egress import SelectorCoverageError

                try:
                    view_write = not invocation_is_read_only(command, kwargs)
                except SelectorCoverageError:
                    view_write = True
                refusal = cli_ops.public_refusal(view_refusal)
                _log_tool_failure(
                    tool=command.name,
                    request_id=mcp_request_id(),
                    code=str(refusal["code"]),
                    duration_ms=0.0,
                    message=str(refusal["message"]),
                )
                return agent_refusal_result(
                    refusal,
                    view_refusal,
                    command.name,
                    set_arguments(kwargs),
                    (p.name for p in visible),
                    write=view_write,
                    default_detail=getattr(command, "response_detail", None),
                )
            if command.executor == "control_plane":
                # The gateway answers these before the cell sees them. A call that
                # arrives anyway is refused here, ahead of the call ledger, the
                # writer lease and any vault access, so a read-only or paused
                # cell answers the same way. The effect comes from the command's
                # own classification, as the invoke path below derives it.
                started = time.perf_counter()
                from .commands import invocation_is_read_only
                from .governance.egress import SelectorCoverageError

                try:
                    gateway_write = not invocation_is_read_only(command, kwargs)
                except SelectorCoverageError:
                    gateway_write = True
                refusal = gateway_required_error(command.name).as_public_dict()
                _log_tool_failure(
                    tool=command.name,
                    request_id=mcp_request_id(),
                    code=str(refusal["code"]),
                    duration_ms=round((time.perf_counter() - started) * 1000, 2),
                    message=str(refusal["message"]),
                )
                from . import cli_ops

                return agent_refusal_result(
                    refusal,
                    None,
                    command.name,
                    set_arguments(kwargs),
                    (p.name for p in visible),
                    write=gateway_write,
                    default_detail=getattr(command, "response_detail", None),
                )
            from .commands import (
                invocation_dispatches_write,
                invocation_is_read_only,
                invocation_writes_outside_writer,
            )
            from .governance.egress import SelectorCoverageError
            from .read_door import command_dispatcher, in_door

            invoke_command = command_dispatcher()
            try:
                invocation_read_only = invocation_is_read_only(command, kwargs)
            except SelectorCoverageError:
                # The dispatcher will acquire writer authority and reject the
                # uncovered selector before its leaf. This preliminary result
                # exists only to keep retry/admission metadata conservative.
                invocation_read_only = False
            from . import call_ledger

            reads_only = invocation_read_only and not invocation_writes_outside_writer(command, kwargs)
            call_ledger.note_call_access(reads_only)
            request_id = mcp_request_id()
            tool_name = command.name
            # Computed at most once per call, and only for a mutation: a
            # read-only invocation must never call `mcp_retry_scope()` at
            # all (a live dependency lookup), so the same value is reused
            # here for logging instead of a second, independent call.
            explicit_key = None if invocation_read_only else mcp_idempotency_key()
            if explicit_key is not None and (
                not principal.resolved
                or principal.audience_id == principal_module.MOST_RESTRICTIVE_AUDIENCE
            ):
                raise authorization_request.AuthorizationContextUnavailable
            retry_scope = (
                None if invocation_read_only else
                principal.audience_id if explicit_key is not None else mcp_retry_scope()
            )
            # Omitted transport metadata keeps the existing dispatcher call shape.
            retry_options = {
                "idempotency_key": explicit_key,
                "idempotency_principal_scope": principal.audience_id,
            } if explicit_key is not None else {}
            t0 = time.perf_counter()
            returned_from_invoke = False
            try:
                if not reads_only and not principal_module.sign_in_allows_writes():
                    # Before the dispatcher, so no queue and no store takes custody of the call.
                    raise cli_ops.OpError(
                        "SIGN_IN_READS_ONLY",
                        "Nothing was saved: this app is signed in to read only.",
                        "The person can connect the app again, with the scope `exomem:write` too.",
                        details={"committed": False, "user_summary": (
                            "This app may only read your memory, so nothing was saved. "
                            "To let it save, connect it again and allow it to write.")},
                    )
                from .collection_store import connection
                from .collection_store.governance import _StaleQueryHistoryProjection

                # The dispatcher's terminal filter released this result: every return of
                # `invoke_command` over a vault passes it, so a second pass here only redecided it.
                # One whole reread handles ordinary movement without holding old authority or retrying writes.
                for refreshed in (False, True):
                    try:
                        owed.clear()
                        call_spans.mark("command.leaf_start")
                        leaf_cpu_ns = time.thread_time_ns()
                        result = invoke_command(
                            command,
                            *injected,
                            mutation_request_id=request_id,
                            implicit_idempotency_scope=retry_scope if explicit_key is None else None,
                            **retry_options,
                            **kwargs,
                        )
                        returned_from_invoke = True
                    except _StaleQueryHistoryProjection:
                        if not invocation_read_only:
                            raise
                        budget = request_budget.current()
                        if refreshed or (budget is not None and budget.remaining() <= 0):
                            raise connection.release_changed("the collection changed during its release checks") from None
                        # Discard every old field; the reread must admit the original read again.
                    else:
                        break
                    finally:
                        # A refusal can spend the whole request in the dispatcher too.
                        call_spans.record_span_since(
                            "command.leaf", "command.leaf_start", outside_body=True, thread_cpu_from_ns=leaf_cpu_ns
                        )
                        call_spans.mark("command.leaf_done")
                        done_cpu_ns = time.thread_time_ns()
                if recalls:
                    # The release is proved and its receipt is written: from here on the recall counts as given out.
                    request_budget.begin_release()
                    owed.release(result)
                    fits = fits and isinstance(result, dict) and "user_summary" in result
                    if not fits and isinstance(result, dict):
                        owed.record(result)
                from .governance import scrubber as governance_scrubber

                if governance_scrubber._issuance_projection_context(result) is not None:
                    from fastmcp.tools import ToolResult
                    from mcp.types import TextContent

                    redacted_text, blocked = governance_scrubber.scrub_value(dict(result))
                    if not blocked:
                        raise authorization_request.AuthorizationContextUnavailable
                    result = ToolResult(
                        content=[
                            TextContent(
                                type="text",
                                text=json.dumps(
                                    redacted_text,
                                    ensure_ascii=False,
                                    separators=(",", ":"),
                                ),
                            )
                        ],
                        structured_content=dict(result),
                    )
                if tool_name == "activate_context":
                    try:
                        observation = current_activation_result()
                        if observation is not None:
                            observation.capture(result)
                    except Exception:  # noqa: BLE001 - telemetry must not change the response
                        pass
                # The read door's reply is the engine's, which already speaks this surface's names.
                rendered_here = isinstance(result, dict) and not in_door()
                if rendered_here:
                    if (
                        serves_no_rendered()
                        and kwargs.get("output_format") is None
                        and "rendered" in result
                    ):
                        # The structured reply already carries the released rows. An explicit
                        # export keeps its rendering, as do calls through the grouped command.
                        result = {key: value for key, value in result.items() if key != "rendered"}
                    if not (serves_no_rendered() and "projection" in result):
                        # A flat Records page holds exact values. A stored object can look like an authored route.
                        result = capabilities.project_call_routes(result, strict=False)
                if getattr(command, "names_pages", False) and rendered_here:
                    from . import page_names

                    # After the dispatcher's release, so the filter judged the paths it names.
                    result = page_names.name_released_reply(
                        injected[0], result, keep_paths=kwargs.get("detail") == "full"
                    )
                released = result
                if tool_name == "activate_context" and isinstance(result, dict):
                    # The recall projection lives at the MCP seam only: REST and the
                    # CLI receive the full packet with `user_summary` and `limits`.
                    from . import recall_summary

                    result = recall_summary.project(
                        result, str(kwargs.get("response_detail") or "compact")
                    )
                projected = result
                if takes_store():
                    # After the leaf's fields and before the notices: which vault served this call.
                    result = with_store_block(result, injected[0])
                # Last, after the egress filter: the notice is the gateway's own text, never vault content.
                result = with_service_notice(result)
                result = with_disk_warning(result, tool_name, principal, injected[0])
                result = with_access_warning(result, principal, injected[0])
                if fits:
                    result = fitted_recall(
                        released, result, [key for key in result if key not in projected], asked, injected[0], owed)
                else:
                    result = with_update_notice(result, injected[0])
                call_spans.record_span_since(
                    "command.postfilter", "command.leaf_done", thread_cpu_from_ns=done_cpu_ns
                )
                _log_tool_success(
                    tool=tool_name,
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    retry_scope=retry_scope,
                )
                if tool_name == "review_memory":
                    from . import write_intake

                    return write_intake.prepare_reference_result(result)
                if (
                    principal.read_view is not None
                    and (served := _READ_VIEW_SERVED.get()) is not None
                    and not (isinstance(result, dict) and isinstance(result.get("error"), dict))
                ):
                    # The echo confirms the view to its caller; a release that ignored the key sends none,
                    # and neither does a leaf that answers with a refusal envelope.
                    served["view"] = principal.read_view
                return result
            except (Exception, request_budget.ReadBudgetExhausted) as error:
                from . import cli_ops

                stopped = isinstance(error, request_budget.ReadBudgetExhausted)
                owed.drop(error)
                if stopped and recalls and request_budget.caller_left():
                    raise  # Nobody waits for an answer.
                if stopped:
                    if request_budget.current_checkpoint() is not None:
                        raise  # The caller that set this allowance answers for it.
                    # The dispatcher answers its own, so this one came from this surface's handling of the result.
                    from .writer_lease import resend_replays, stopped_answer

                    error = stopped_answer(error, write=not reads_only, replayable=resend_replays(
                        command, kwargs, key=explicit_key, scope=retry_scope))
                duration_ms = round((time.perf_counter() - t0) * 1000, 2)
                if isinstance(
                    error,
                    (
                        authorization_request.AuthorizationContextUnavailable,
                        authorization_request.AuthorizationRouteUnclassified,
                    ),
                ):
                    # Lost authority answers with the content-free native tool
                    # error that the authorization middleware also raises.
                    raise
                refusal = cli_ops.public_refusal(error)
                if refusal is None:
                    raise
                writes = not invocation_read_only or invocation_dispatches_write(command, kwargs)
                if returned_from_invoke and writes and not stopped:
                    # The leaf returned before this surface's own handling of its result refused.
                    from .writer_lease import post_leaf_refusal

                    refusal = cli_ops.public_refusal(post_leaf_refusal(error)) or refusal
                _log_tool_failure(
                    tool=tool_name,
                    request_id=request_id,
                    code=str(refusal.get("code") or "OP_ERROR"),
                    duration_ms=duration_ms,
                    message=str(refusal.get("message") or ""),
                    retry_scope=retry_scope,
                    refusal_holder=mutation_journal.refusal_holder(error),
                )
                return agent_refusal_result(
                    refusal,
                    error,
                    command.name,
                    set_arguments(kwargs),
                    (p.name for p in visible),
                    # A redeem's refusal is its dispatched save's, kept reference included.
                    write=writes,
                    default_detail=getattr(command, "response_detail", None),
                )

    wrapper.__signature__ = new_sig  # type: ignore[attr-defined]
    wrapper.__name__ = name or leaf.__name__
    wrapper.__qualname__ = wrapper.__name__
    wrapper.__doc__ = description if description is not None else leaf.__doc__
    ann = {
        p.name: p.annotation
        for p in visible
        if p.annotation is not inspect.Parameter.empty
    }
    if "return" in resolved:
        ann["return"] = resolved["return"]
    wrapper.__annotations__ = ann
    return wrapper


def _request_dependencies() -> types.ModuleType | None:
    """FastMCP's request-context accessors, or None where no MCP call can be active.

    Only FastMCP or the MCP SDK sets a request context, and a process imports them before it
    serves. A process that imported neither, such as a CLI command, has no MCP call;
    importing FastMCP to find that out cost each CLI start about half a second.
    """
    if "fastmcp" not in sys.modules and "mcp" not in sys.modules:
        return None
    from fastmcp.server import dependencies

    return dependencies


_ABSENT = object()


def _mcp_request_meta(key: str) -> object:
    """One request metadata value of the current MCP call, or `_ABSENT`."""
    dependencies = _request_dependencies()
    if dependencies is None:
        return _ABSENT
    try:
        request_context = dependencies.get_context().request_context
    except (LookupError, RuntimeError):
        return _ABSENT
    metadata = request_context.meta if request_context is not None else None
    if metadata is None or key not in metadata:
        return _ABSENT
    return metadata[key]


def mcp_read_view() -> str | None:
    """The read view that the call selects in its request metadata, or None. Raises `READ_VIEW_UNKNOWN`."""
    from .governance import read_view

    value = _mcp_request_meta(read_view.META_KEY)
    return None if value is _ABSENT else read_view.parse(value)


def mcp_selects_read_view() -> bool:
    """Whether the current MCP call sends the read view key, valid or not; outside a call, False."""
    from .governance import read_view

    return _mcp_request_meta(read_view.META_KEY) is not _ABSENT


def _admit_read_view(command: Command, view: str, vault_root: object) -> None:
    """Refuse a view that `command` does not declare, then a view that no scope of the active policy serves.

    Each operation that accepts a view is its own command in this release, so its command declares the
    feature; a command that also carries other operations refuses the view on them itself.
    """
    from .governance import policy, read_view

    if read_view.FEATURE not in command.mcp_meta.get(capabilities.SERVICE_CAPABILITIES_META_KEY, ()):
        raise read_view.unsupported(current_rendering() or command.name)
    if not isinstance(vault_root, Path) or read_view.serving_scope(policy.load(vault_root), view) is None:
        raise read_view.undeclared(view)


#: The view that served the current MCP call, which its wrapper records. A holder rather than a value: the
#: wrapper runs in a worker thread, whose context changes never reach the middleware that echoes the view.
_READ_VIEW_SERVED: ContextVar[dict[str, str] | None] = ContextVar("exomem_read_view_served", default=None)


@contextmanager
def read_view_served_scope():
    """Collect the view that served this call; the holder stays empty for a refusal or a call without a view."""
    served: dict[str, str] = {}
    reset = _READ_VIEW_SERVED.set(served)
    try:
        yield served
    finally:
        _READ_VIEW_SERVED.reset(reset)


def mcp_idempotency_key() -> str | None:
    """Consume an explicit key without enlarging advertised tool schemas."""
    key = _mcp_request_meta(MCP_IDEMPOTENCY_META_KEY)
    if key is _ABSENT:
        return None
    if not isinstance(key, str) or not key:
        raise ValueError("INVALID_IDEMPOTENCY_KEY: MCP metadata requires a nonempty string")
    return key


#: The one session identity of a stdio connection. One stdio server process serves
#: exactly one client, but `mcp` builds a new `Connection` for every stdio request,
#: so FastMCP's own `session_id` (cached on that connection) is a new uuid per call.
#: A uuid4 per process cannot collide with a concurrent stdio server.
_STDIO_SESSION_ID = str(uuid.uuid4())


def _mcp_transport(headers: Mapping[str, str]) -> str:
    """`http` or `stdio` for one MCP call: request headers exist only on the HTTP transports.

    The single transport signal; `mcp_caller_identity` and `mcp_session_id` both read it,
    and both pass `get_http_headers(include_all=True)`. FastMCP's default call strips
    `host` and `accept` among others, so a request carrying only those would read as
    stdio and share the process-wide session id.
    """
    return "http" if headers else "stdio"


def mcp_session_id() -> str | None:
    """The conversation session of the active MCP call, or None outside one.

    HTTP keeps FastMCP's `session_id` unchanged. stdio returns the process-wide
    `_STDIO_SESSION_ID`, so every call on one connection shares one session. The
    shared id needs both FastMCP's explicit stdio transport (set only by the stdio
    runner) and no request headers; any other combination keeps the per-call id, so
    an unexpected transport shares nothing.
    """
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        context = dependencies.get_context()
        if (
            getattr(context, "transport", None) == "stdio"
            and _mcp_transport(dependencies.get_http_headers(include_all=True)) == "stdio"
        ):
            return _STDIO_SESSION_ID
        # A null session id must not collapse every caller into a "None" entry.
        session_id = context.session_id
        return str(session_id) if session_id else None
    except (AttributeError, LookupError, RuntimeError, ValueError):
        return None


def mcp_session_is_per_call() -> bool:
    """Whether the active MCP call's session id stands for this one call alone.

    The service runs stateless HTTP. FastMCP then makes a new id for each request that brings no session header, so
    such an id names a request and never a conversation.
    """
    dependencies = _request_dependencies()
    if dependencies is None:
        return False
    headers = dependencies.get_http_headers(include_all=True)
    return _mcp_transport(headers) == "http" and not str(headers.get("mcp-session-id") or "").strip()


#: Where ChatGPT names the conversation of a tool call: an id without a name, the same for each call of one conversation.
_CONVERSATION_META = "openai/session"


def mcp_conversation_id() -> str | None:
    """The conversation that the client's app names in the `_meta` of the active MCP call, or None."""
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    request = dependencies.get_context().request_context
    value = ((request.meta if request is not None else None) or {}).get(_CONVERSATION_META)
    return value if isinstance(value, str) and value else None


def mcp_retry_scope() -> str | None:
    """Return a stable, privacy-safe principal scope for bounded MCP replay."""
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        access_token = dependencies.get_access_token()
        claims = getattr(access_token, "claims", None) or {}
        subject = str(claims.get("sub") or "").strip()
        if subject:
            issuer = str(claims.get("iss") or "verified-principal").strip()
            digest = hashlib.sha256(f"{issuer}\0{subject}".encode()).hexdigest()
            return f"principal:{digest}"

        headers = dependencies.get_http_headers(include={"authorization"})
        authorization = headers.get("authorization", "").strip()
        scheme, separator, credential = authorization.partition(" ")
        if separator and scheme.lower() == "bearer" and credential.strip():
            digest = hashlib.sha256(credential.strip().encode("utf-8")).hexdigest()
            return f"bearer:{digest}"
        session_id = mcp_session_id()
        return f"session:{session_id}" if session_id else None
    except (LookupError, RuntimeError):
        return None


def mcp_request_id() -> str:
    """Return one canonical correlation ID for the active MCP tool call."""
    active = _MCP_REQUEST_ID.get()
    if active is not None:
        return active
    dependencies = _request_dependencies()
    if dependencies is None:
        return str(uuid.uuid4())
    try:
        # Accepted under the `x-evermatter-` spelling too; writers flip in a
        # later release.
        headers = dependencies.get_http_headers(
            include=set(wire_headers.spellings("x-exomem-request-id"))
        )
        canonical = canonical_request_id(
            wire_headers.read(headers.get, "x-exomem-request-id")
        )
        if canonical is not None:
            return canonical
    except (LookupError, RuntimeError):
        pass
    return str(uuid.uuid4())


def mcp_caller_identity() -> dict[str, str | None]:
    """Who is calling: MCP client name/version, transport, and session.

    The MCP initialize handshake carries `clientInfo`, so the server already
    knows whether a call came from claude.ai, ChatGPT, Codex, or a local CLI --
    and then discards it. Every existing journal is therefore one
    undifferentiated stream across every connected client, which is exactly the
    distinction an operator needs first when one client's calls are failing.

    Deliberately *not* hashed, unlike `mcp_retry_scope`. A client's product name
    and version identify software, not a person: it is the same class of value
    as a `User-Agent`, and hashing it would destroy the only field that answers
    "which client?" while protecting nothing. The per-principal identity stays
    hashed and separate.

    The name comes from `clientInfo`, then (cloud mode only) the gateway's
    `cloud_cell.GATEWAY_CLIENT_HEADER`, then `User-Agent`.
    `app_id` comes only from the Cloud gateway's authenticated grant UUID.
    It correlates owner activity and never participates in authorization.

    Never raises. Outside an MCP call every field is simply `None`.
    """
    identity: dict[str, str | None] = {
        "client_name": None,
        "client_version": None,
        "transport": None,
        "session_id": None,
        "app_id": None,
    }
    dependencies = _request_dependencies()
    if dependencies is None:
        return identity
    try:
        context = dependencies.get_context()
    except (LookupError, RuntimeError):
        return identity
    try:
        params = getattr(context.session, "client_params", None)
        info = getattr(params, "client_info", None)
        if info is not None:
            identity["client_name"] = str(getattr(info, "name", "") or "") or None
            identity["client_version"] = str(getattr(info, "version", "") or "") or None
    except (AttributeError, LookupError, RuntimeError, ValueError):
        pass
    identity["session_id"] = mcp_session_id()
    try:
        headers = dependencies.get_http_headers(include_all=True)
        identity["transport"] = _mcp_transport(headers)
        from . import cloud_cell

        identity["app_id"] = gateway_app_id()
        if not identity["client_name"]:
            if cloud_cell.cloud_mode_enabled():
                # Accepted under the `x-evermatter-` spelling too; writers flip
                # in a later release.
                gateway_client = str(
                    wire_headers.read(headers.get, cloud_cell.GATEWAY_CLIENT_HEADER) or ""
                ).strip()
                identity["client_name"] = gateway_client or None
        agent = str(headers.get("user-agent", "") or "").strip()
        if agent and not identity["client_name"]:
            identity["client_name"] = agent
    except (LookupError, RuntimeError):
        identity["transport"] = identity["transport"] or "stdio"
    return identity


def mcp_protocol_features() -> dict[str, typing.Any]:
    """The protocol revision, declared capabilities and declared extensions of the active MCP call.

    `client_capabilities` names the capabilities the client set (`roots`, `sampling`, `tasks`,
    and `elicitation.<mode>` for each elicitation mode). Every name is a field of the SDK's own
    typed model, so the set is closed. `client_extensions` is the sorted identifiers of the
    extensions the client declared, which the client chooses. `None` means the request does
    not say, which is not the same as `[]`, a client that declares nothing: stateless HTTP on
    a revision before 2026-07-28 keeps no handshake. The SDK fills `client_capabilities` from
    the initialize exchange, or on 2026-07-28 from each request's own envelope. Protocol
    identifiers only: no request content.

    Never raises. Outside an MCP call every value is `None`.
    """
    features: dict[str, typing.Any] = {
        "protocol_version": None, "client_capabilities": None, "client_extensions": None,
    }
    dependencies = _request_dependencies()
    if dependencies is None:
        return features
    version = capabilities = None
    try:
        context = dependencies.get_context()
        version = getattr(context.request_context, "protocol_version", None)
        # Raises RuntimeError on a server-side call that no client session carries.
        session = context.session
        version = version or session.protocol_version
        capabilities = session.client_capabilities
    except (AttributeError, LookupError, RuntimeError, ValueError):
        pass
    if isinstance(version, str) and version:
        features["protocol_version"] = version
    if capabilities is None:
        return features
    names: list[str] = []
    for capability in type(capabilities).model_fields:
        value = getattr(capabilities, capability)
        if value is None or capability == "extensions":
            continue
        if capability == "elicitation":
            # The modes are the typed model's own fields, which drops any mode the client invented.
            # An empty object is the 2025-06-18 spelling of form mode, which 2025-11-25 keeps.
            modes = [mode for mode in type(value).model_fields if getattr(value, mode) is not None]
            names.extend(f"elicitation.{mode}" for mode in modes or ["form"])
        else:
            names.append(capability)
    features["client_capabilities"] = sorted(names)
    features["client_extensions"] = sorted(capabilities.extensions or ())
    return features


def gateway_client_context() -> str | None:
    """The engagement context the Cloud gateway declared for this request.

    Cloud mode only, for the reason `cloud_cell.GATEWAY_CONTEXT_HEADER` gives.
    A value outside the closed context set is ignored, not refused: the header
    tunes eagerness only, and name detection still answers without it.
    """
    from . import cloud_cell, prominence

    if not cloud_cell.cloud_mode_enabled():
        return None
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        # Accepted under the `x-evermatter-` spelling too; writers flip in a
        # later release.
        value = wire_headers.read(
            dependencies.get_http_headers().get, cloud_cell.GATEWAY_CONTEXT_HEADER
        )
    except (LookupError, RuntimeError):
        return None
    return value if value in prominence.CONTEXTS else None


def gateway_app_origin() -> str | None:
    """The person-facing app origin the Cloud gateway declared for this request, or None.

    Cloud mode only, for the reason `cloud_cell.GATEWAY_APP_ORIGIN_HEADER` gives. Only a strict
    `https` origin is returned — scheme, host and an optional port, with no userinfo, path, query
    or fragment — so a reply never builds a link on a caller-shaped value. The origin tunes the
    reply's handoff only; it is never a tool argument or part of a tool schema.
    """
    from . import cloud_cell, cloud_origin

    if not cloud_cell.cloud_mode_enabled():
        return None
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        value = wire_headers.read(dependencies.get_http_headers().get, cloud_cell.GATEWAY_APP_ORIGIN_HEADER)
    except (LookupError, RuntimeError):
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    return cloud_origin.https_origin(value)


_service_notice_ignored_logged = False


def _note_ignored_service_notice() -> None:
    """Say without quoting it that a header was ignored: a warning the first time, debug after.

    A gateway and a cell that disagree on the header's shape would otherwise lose every notice
    unseen; one warning per process makes that visible at the default level without flooding it.
    A cataloged event, not free text: a cloud cell's log redacts any other message.
    """
    global _service_notice_ignored_logged
    from .log_events import log_event

    level = logging.DEBUG if _service_notice_ignored_logged else logging.WARNING
    _service_notice_ignored_logged = True
    log_event(_log, level, "cloud_service_notice_ignored")


def gateway_service_notice() -> dict[str, typing.Any] | None:
    """The service notice the Cloud gateway forwarded with this request, or None.

    Cloud mode only, for the reason `cloud_cell.GATEWAY_SERVICE_NOTICE_HEADER` gives. A header
    that is not a valid notice is ignored and never fails the call.
    """
    from . import cloud_cell

    if not cloud_cell.cloud_mode_enabled():
        return None
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        # Accepted under the `x-evermatter-` spelling too; writers flip in a
        # later release.
        value = wire_headers.read(
            dependencies.get_http_headers().get, cloud_cell.GATEWAY_SERVICE_NOTICE_HEADER
        )
    except (LookupError, RuntimeError):
        return None
    if value is None:
        return None
    notice = cloud_cell.parse_service_notice(value)
    if notice is None:
        _note_ignored_service_notice()
    return notice


def takes_another_key(schema: typing.Any) -> bool:
    """Does a reply under this output schema accept one more top-level key?"""
    if not isinstance(schema, dict):
        return True
    definitions = schema.get("$defs", {})
    if schema.get("x-fastmcp-wrap-result"):
        schema = schema.get("properties", {}).get("result", {})
    reference = schema.get("$ref") if isinstance(schema, dict) else None
    if isinstance(reference, str) and reference.startswith("#/$defs/"):
        schema = definitions.get(reference.removeprefix("#/$defs/"), {})
    return not isinstance(schema, dict) or schema.get("additionalProperties", True) is not False


def _return_takes_another_key(annotation: typing.Any) -> bool:
    """Whether the output schema that FastMCP derives from a tool's return annotation accepts another key."""
    if annotation is None or annotation is inspect.Signature.empty:
        return True
    try:
        schema = TypeAdapter(annotation).json_schema(mode="serialization")
    except Exception:  # noqa: BLE001 - an annotation that pydantic cannot render publishes no schema
        return True
    return takes_another_key(schema)


def with_store_block(result: typing.Any, vault_root: Path | None = None) -> typing.Any:
    """`result` with the serving vault's `store` block after the leaf's fields, when it is a JSON object.

    It goes before the notices, which the caller adds after it. It replaces a `store` key that a
    leaf returned, so one name keeps one meaning. A result that is not an object passes unchanged.
    The result is copied, never changed in place.
    """
    payload = result
    if not isinstance(result, dict) and isinstance(result, fastmcp_types.ToolResult):
        payload = result.structured_content
    if not isinstance(payload, dict):
        return result
    from . import serving_vault

    try:
        block = serving_vault.block(vault_root if vault_root is not None else serving_vault.bound_root())
    except Exception:  # noqa: BLE001 - the block names the vault; a failure to build it never fails the call
        _log.warning("the store block could not be built", exc_info=True)
        return result
    stamped = {key: item for key, item in payload.items() if key != "store"} | {"store": block}
    from .collection_store import governance as canonical_governance

    if (evidence := canonical_governance._metadata_evidence(payload)) is not None:  # noqa: SLF001
        # A plain copy drops the canonical metadata provenance that a release of this result reads after the
        # seam (the projection-access tests do). The block is the service's own text and grants no owner, so
        # adding it is a trusted terminal transformation, as egress's are.
        stamped = canonical_governance._seal_metadata_projection(stamped, evidence)  # noqa: SLF001
    if payload is result:
        return stamped

    content = result.content
    if content and isinstance(first := content[0], fastmcp_types.TextContent):
        # Media repeats its metadata before the images. A separate issuance projection can withhold fields.
        try:
            text = json.loads(first.text)
        except ValueError:
            text = None
        if text == payload:
            updated = first.model_copy(update={"text": json.dumps(stamped, ensure_ascii=False, separators=(",", ":"))})
            content = [updated, *content[1:]]
    return result.model_copy(update={"structured_content": stamped, "content": content})


def with_service_notice(result: typing.Any) -> typing.Any:
    """`result` with this request's service notice added as its last field, when it is a JSON object.

    The connected assistant reads the whole result and tells the person. The notice goes last so
    that the `positions` block keeps leading an `activate_context` packet (see `governance.egress`).
    A result that is not an object has no place for the field and is returned as it is. The result
    is copied, never changed in place: a replayed write may hand back an object that the dispatcher
    keeps. The size reports that a leaf computed do not count the notice.
    """
    if not isinstance(result, dict):
        return result
    notice = gateway_service_notice()
    if notice is None:
        return result
    return {key: item for key, item in result.items() if key != "service_notice"} | {"service_notice": notice}


#: The two replies that open a session with the owner's assistant: the one place to say the disk is running low.
DISK_WARNING_COMMANDS = frozenset({"bootstrap", "activate_context"})


def with_disk_warning(result: typing.Any, command_name: str, principal: typing.Any, vault_root: Path) -> typing.Any:
    """`result` with `disk_warning` as a field when the local owner's disk is near its floor or a save waits too long.

    Only the owner of a local personal service hears it: a cloud cell's disk belongs to its host, and another
    principal's assistant cannot act on it. Like the service notice, it is the service's own text, copied in and
    never changed in place. Any failure reading the disk leaves the reply as it was.
    """
    from . import cloud_cell
    from .governance import principal as principal_module

    if (
        not isinstance(result, dict)
        or command_name not in DISK_WARNING_COMMANDS
        or cloud_cell.cloud_mode_enabled()
        or principal.audience_id != principal_module.OWNER_AUDIENCE
    ):
        return result
    from . import disk_report

    try:
        line = disk_report.warning(vault_root)
    except Exception:  # noqa: BLE001 - the line is a courtesy; it must not fail the call
        _log.debug("disk warning skipped", exc_info=True)
        return result
    if line is None:
        return result
    return {key: item for key, item in result.items() if key != "disk_warning"} | {"disk_warning": line}


def with_access_warning(result: typing.Any, principal: typing.Any, vault_root: Path | None) -> typing.Any:
    """`result` with `access_warning` as a field while the owner's `_access.yaml` is not the rules in force.

    Every reply to the owner carries it, because each one may show a page that the file was meant to hide, or miss one
    that it no longer hides. Another caller learns nothing about the owner's rules.
    """
    from . import access
    from .governance import principal as principal_module

    if not isinstance(result, dict) or vault_root is None or principal.audience_id != principal_module.OWNER_AUDIENCE:
        return result
    try:
        line = access.unread_rules(vault_root)
    except Exception:  # noqa: BLE001 - a write may have committed, so its reply must not fail for the line
        _log.warning("the access warning could not be built", exc_info=True)
        return result
    if line is None:
        return result
    return {key: item for key, item in result.items() if key != "access_warning"} | {"access_warning": line}


def gateway_app_id() -> str | None:
    """The canonical id of the connected app that made this request, or None.

    Cloud mode only: the id is the gateway's authenticated grant UUID, which no caller can send
    (the gateway forwards only allowlisted caller headers, `mcp-param-*`).
    """
    from . import cloud_cell

    if not cloud_cell.cloud_mode_enabled():
        return None
    dependencies = _request_dependencies()
    if dependencies is None:
        return None
    try:
        # Accepted under the `x-evermatter-` spelling too; writers flip in a
        # later release.
        return cloud_cell.canonical_app_id(
            wire_headers.read(
                dependencies.get_http_headers().get, cloud_cell.GATEWAY_APP_ID_HEADER
            )
        )
    except (LookupError, RuntimeError):
        return None


def with_update_notice(result: typing.Any, vault_root: Path) -> typing.Any:
    """`result` with `update_notice` added as its last field the first time a release with notes
    reaches the calling app, when it is a JSON object.

    Like `with_service_notice`: the assistant reads the whole result and tells the person once, the
    result is copied and never changed in place, and a result that is not an object is returned as
    it is, without using up the notice. A call without a canonical app id gets nothing. The cell
    records the app's version before this adds the field (`release_notes.update_notice`), and any
    failure there leaves the call's result as it was.
    """
    if not isinstance(result, dict):
        return result
    app_id = gateway_app_id()
    if app_id is None:
        return result
    from . import release_notes

    try:
        notice = release_notes.update_notice(vault_root, app_id)
    except Exception:  # noqa: BLE001 - the notice is a courtesy; it must not fail the call
        _log.debug("update notice skipped", exc_info=True)
        return result
    if notice is None:
        return result
    return {key: item for key, item in result.items() if key != "update_notice"} | {"update_notice": notice}


def _lacks(fitted: typing.Any) -> tuple[float, ...]:
    """What a fitted recall lacks, to compare by; one that did not fit lacks more than any (`recall_fit.Fitted.lacks`)."""
    return (math.inf,) if fitted is None else fitted.lacks


def fitted_recall(
    released: dict[str, typing.Any], reply: dict[str, typing.Any], appended: Iterable[str],
    arguments: Mapping[str, typing.Any], vault_root: Path, owed: recall_delivery.Queue,
) -> dict[str, typing.Any]:
    """The compact recall `reply` within the caller's `max_chars`, with only what it holds recorded as delivered.

    A caller that named no `max_chars` gets a reply that grows for what the turn needs (`recall_fit.fit`).

    The connector's last step for a recall: `released` is the packet as the terminal filter released it, whichever
    engine compiled it, and `appended` names the fields that this seam put beside its projection. `owed` holds what the
    recall gives out only once (`recall_delivery`).
    """
    from . import (
        capture_carrier,
        recall_fit,
        release_notes,
        reporting_detail,
        working_set,
        write_intake,
        write_intake_recall,
    )
    from .read_door import fit_basis, left_out, note_fit

    whole, added = reply, {key: reply[key] for key in appended}
    pending = None
    try:
        app_id = gateway_app_id()
        pending = release_notes.pending_update_notice(vault_root, app_id) if app_id is not None else None
    except Exception:  # noqa: BLE001 - the notice is a courtesy; it must not fail the call
        _log.debug("update notice skipped", exc_info=True)
    if pending is not None:
        added["update_notice"] = pending[0]
    size = working_set.clamp_budget(arguments.get("max_chars"))
    unnamed = arguments.get("max_chars") is None
    # The conditions of `server.SaveNoticeMiddleware`, which leaves a recall that this settled as it is.
    # They go into the fitted reply below, in one form for the room and the text.
    notices, released = write_intake_recall.read(
        vault_root, released, notice=not mcp_selects_read_view() and not write_intake.preparing_reference())
    # A packet too small for the policy has none in full detail either: `with_owed` adds it for the fit alone.
    policy_in_full = "capture_policy" in released
    released = capture_carrier.with_owed(
        released, vault_root, arguments.get("continuity"), purpose=arguments.get("purpose"))
    # Each fit below asks the same question of the same leads, so one look-up answers them all.
    opens = functools.cache(functools.partial(
        recall_fit.refs_that_open, vault_root, released, arguments.get("purpose")))
    within = functools.partial(
        recall_fit.fit, released, added, turn=str(arguments.get("turn") or ""), opens=opens,
        grows=unnamed or size < working_set.MAX_BUDGET_CHARS, policy_in_full=policy_in_full,
        **recall_fit.bounds(vault_root),
    )
    reporting = reporting_detail.room(vault_root)
    # Without a named size, `size` is the safety net: general lists give way well below it.
    size_left = (working_set.LISTS_BUDGET_CHARS if unnamed else size) - reporting

    def fit(limit: int) -> recall_fit.Fitted | None:
        # What the notices take of `limit`, they take of the safety net too.
        return within(limit, carry=size - reporting - (size_left - limit) if unnamed else None)

    proof = fit_basis(released, added, size_left)
    form = write_intake_recall.WHOLE
    room = notices.room(form)
    fitted = fit(size_left - room)
    # A reply that grew past the default size for what the turn needs spends none of that growth on the notices.
    grew = bool(unnamed and room and fitted and recall_fit.text_chars(fitted.reply)
                > size_left - room + recall_fit.lines_chars(fitted.reply))
    if room and (fitted is None or fitted.cut or grew) and notices.takes_short():
        # One sentence in a cut reply: the notices take no room from what the turn reached.
        form = write_intake_recall.SHORT
        short = notices.room(form)
        # What the whole notices left room for fits beside the sentence too. More room can keep long rows and so cost a
        # lead, and then that one is the better reply.
        fitted = min([fit(size_left - short), *([fitted] if short <= room else ())], key=_lacks)
    elif room and _lacks(fitted):
        # The notices give way to each find or standing line without room, and only as far as that lets the reply hold more.
        forms = {level: fit(size_left - notices.room(level)) for level in write_intake_recall.LEVELS[1:]}
        least = min(map(_lacks, forms.values()))
        if least < _lacks(fitted):
            form, fitted = next((level, found) for level, found in forms.items() if _lacks(found) == least)
    told = 0
    if fitted is None and room:
        # Notices never take the answer's place: where nothing fits beside them, they go, but for a line on a wrong save.
        form = write_intake_recall.GONE
        told = notices.room(form)
        fitted = fit(size_left - told)
    # A recall never refuses for lack of room: a size too small for any answer grows until one fits.
    limit = size
    while fitted is None and limit < working_set.MAX_BUDGET_CHARS:
        limit = min(limit * 2, working_set.MAX_BUDGET_CHARS)
        fitted = within(limit - reporting - told)
    if fitted is None:
        fitted = within(math.inf, grows=False)
    reply = fitted.reply
    owed.record(fitted.packet, reply)
    # Short words alone name fewer references too: not a line's own, and not the path of a lead.
    left_out(whole, reply)
    if pending is not None and "update_notice" in reply and not pending[1]():
        del reply["update_notice"]
    # Before the notices: they and the transport's last login check differ between two readers, and the fit does not.
    note_fit(proof, reply, fitted.shortened)
    return notices.send(reply, form)


def peek_request_id() -> str | None:
    """Return the active MCP request id if one is bound, without minting.

    Unlike `mcp_request_id()`, this never falls back to reading headers or
    generating a fresh uuid — it is for best-effort correlation (e.g. an
    additive JSONL field) from code that may run outside any MCP call at
    all, where minting an id would fabricate a false correlation.
    """
    return _MCP_REQUEST_ID.get()


def canonical_request_id(value: object) -> str | None:
    """Return a canonical UUIDv4 request ID or reject caller-controlled log text."""
    clean = str(value or "").strip()
    try:
        parsed = uuid.UUID(clean)
    except (AttributeError, ValueError):
        return None
    if parsed.version != 4 or parsed.variant != uuid.RFC_4122 or str(parsed) != clean:
        return None
    return clean


@contextmanager
def mcp_request_correlation(request_id: str | None = None):
    """Bind correlation through outer middleware without starting a call budget."""
    request_id = mcp_request_id() if request_id is None else request_id
    token = _MCP_REQUEST_ID.set(request_id)
    try:
        yield request_id
    finally:
        _MCP_REQUEST_ID.reset(token)


@contextmanager
def mcp_request_context(
    request_id: str,
    *,
    tool: str | None = None,
    arguments: Mapping[str, object] | None = None,
):
    """Bind the middleware correlation ID through the synchronous tool wrapper.

    Yields the minted per-call token: the failure-signal key that stays unique
    even when concurrent calls share a client-supplied request id.

    Reuse the managed preview deadline from authorization. Other requests bind
    their deadline here. The reconcile-class commands wait for the derived state
    and keep their existing graph join.
    """
    with mcp_request_correlation(request_id):
        call_token = uuid.uuid4().hex
        call_reset = _MCP_CALL_TOKEN.set(call_token)
        check = request_budget.current_checkpoint()
        budget = check.budget if check is not None else (
            None if request_budget.is_reconcile_class(tool, arguments)
            else request_budget.RequestBudget(seconds=request_budget.budget_seconds())
        )
        budget_reset = request_budget.set_current(budget)
        activation_reset = _MCP_ACTIVATION_RESULT.set(
            activation_result.Observation() if tool == "activate_context" else None
        )
        try:
            with call_spans.in_flight(call_token):
                yield call_token
        finally:
            _MCP_ACTIVATION_RESULT.reset(activation_reset)
            request_budget.reset_current(budget_reset)
            _MCP_CALL_TOKEN.reset(call_reset)


async def mcp_preview_warming(context, arguments, surface_descriptor=None):
    """Render the same content-free preview retry at either MCP boundary."""
    from .reclassify_source import preview_warming

    return await mcp_read_refusal(context, arguments, preview_warming(), surface_descriptor)


async def mcp_read_refusal(context, arguments, error, surface_descriptor=None, *, write=False):
    """Apply the normal MCP format when release refuses a read, or a check beside a `write`."""
    from . import cli_ops

    name = context.message.name
    tool = await context.fastmcp_context.fastmcp.get_tool(name)
    surface = capabilities.active_surface(surface_descriptor) if surface_descriptor is not None else nullcontext()
    with surface:
        return tool.convert_result(agent_refusal_result(
            cli_ops.public_refusal(error), error, name, arguments, arguments, write=write,
        ))


_SCHEMA_MAPPING_KEYS = ("properties", "$defs", "patternProperties")
_SCHEMA_VALUE_KEYS = ("items", "additionalProperties", "not", "if", "then", "else")
_SCHEMA_LIST_KEYS = ("anyOf", "oneOf", "allOf", "prefixItems")


def compact_input_schema(schema: object, *, optional_property: bool = False) -> object:
    """Drop schema keywords that restate JSON Schema defaults.

    Stops advertising "this optional parameter may be null".

    An optional parameter is already absent from `required`, so `"default":
    null` and a `{"type": "null"}` arm can be omitted from its published schema.
    Required properties and other values retain nullability. Argument validation
    is built from the Python signature, so an explicit null is still accepted.
    """
    if not isinstance(schema, dict):
        return schema
    out: dict = {}
    for key, value in schema.items():
        if key in _SCHEMA_MAPPING_KEYS and isinstance(value, dict):
            out[key] = {
                name: compact_input_schema(
                    item,
                    optional_property=key == "properties" and name not in schema.get("required", []),
                )
                for name, item in value.items()
            }
        elif key in _SCHEMA_VALUE_KEYS:
            out[key] = compact_input_schema(value)
        elif key in _SCHEMA_LIST_KEYS and isinstance(value, list):
            out[key] = [compact_input_schema(item) for item in value]
        else:
            out[key] = value
    if optional_property and "default" in out and out["default"] is None:
        del out["default"]
    # `additionalProperties: true` is the JSON Schema default.
    if out.get("additionalProperties") is True:
        del out["additionalProperties"]
    arms = out.get("anyOf")
    if optional_property and isinstance(arms, list) and {"type": "null"} in arms:
        rest = [arm for arm in arms if arm != {"type": "null"}]
        if len(rest) == 1 and isinstance(rest[0], dict):
            del out["anyOf"]
            out = {**rest[0], **out}
        else:
            out["anyOf"] = rest
    return out


def _closed_selector(
    command_name: str,
    parameter: inspect.Parameter,
    resolved: Mapping[str, object],
    help_text: Mapping[str, str],
) -> inspect.Parameter:
    """Publish a registry-covered selector as the enum the selector registry holds."""
    from .governance.egress import selector_for_command, selector_registry

    selector = selector_for_command(command_name)
    if selector != parameter.name:
        return parameter
    values = tuple(selector_registry()[(command_name, selector)])
    annotation = resolved.get(parameter.name, parameter.annotation)
    declared = _literal_string_values(annotation)
    if declared:
        # Fail the build: a schema that disagrees with the lease and egress registry
        # would advertise values the dispatcher refuses, or hide ones it accepts.
        if set(declared) != set(values):
            raise RuntimeError(
                f"selector Literal and selector registry disagree: {command_name}.{selector}"
            )
        return parameter
    if parameter.default is not inspect.Parameter.empty and parameter.default not in (
        None,
        *values,
    ):
        # Fail the build: an enum that excludes the default makes the default call invalid.
        raise RuntimeError(
            f"selector default outside the selector registry: {command_name}.{selector}"
        )
    closed: object = typing.Literal[values]
    if parameter.default is None:
        closed = closed | None
    return parameter.replace(
        annotation=_annotate_description(closed, help_text.get(parameter.name, ""))
    )


def _annotate_description(annotation: object, description: str) -> object:
    if (
        not description
        or annotation is inspect.Parameter.empty
        or typing.get_origin(annotation) is typing.Annotated
    ):
        return annotation
    return typing.Annotated[annotation, Field(description=description)]


def parse_args_help(doc: str | None, *, continuation: str = " ") -> dict[str, str]:
    """Best-effort `{param: one-line help}` from a Google-style `Args:` block."""
    if not doc:
        return {}
    lines = inspect.cleandoc(doc).splitlines()
    try:
        start = next(i for i, ln in enumerate(lines) if ln.strip() == "Args:")
    except StopIteration:
        return {}
    out: dict[str, str] = {}
    cur: str | None = None
    buf: list[str] = []
    for ln in lines[start + 1:]:
        if ln.strip() and not ln.startswith((" ", "\t")):
            break
        stripped = ln.strip()
        head, sep, rest = stripped.partition(":")
        if sep and head and head.replace("_", "").isalnum() and " " not in head:
            if cur is not None:
                out[cur] = continuation.join(buf).strip()
            cur, buf = head, [rest.strip()]
        elif cur is not None:
            buf.append(stripped)
    if cur is not None:
        out[cur] = continuation.join(buf).strip()
    return out


def type_tag(annotation: object) -> str:
    """Map a resolved type annotation to a REST/CLI coercion tag."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return type_tag(typing.get_args(annotation)[0])
    if origin is typing.Literal:
        values = typing.get_args(annotation)
        if values and all(isinstance(value, str) for value in values):
            return "str"
        return "json"
    if origin is typing.Union or origin is types.UnionType:
        non_none = [a for a in typing.get_args(annotation) if a is not type(None)]
        if len(non_none) == 1:
            return type_tag(non_none[0])
        if len(non_none) == 2 and str in non_none and list[str] in non_none:
            return "str_or_list"
        return "json"
    if annotation is bool:
        return "bool"
    if annotation is int:
        return "int"
    if annotation is str:
        return "str"
    if annotation is dict or origin is dict:
        return "dict"
    if annotation is list or origin is list:
        args = typing.get_args(annotation)
        return "list[str]" if args in ((), (str,)) else "json"
    return "json"


def _literal_string_values(annotation: object) -> tuple[str, ...]:
    """Return registry-style string Literal values, including Optional aliases."""
    origin = typing.get_origin(annotation)
    if origin is typing.Literal:
        values = typing.get_args(annotation)
        return tuple(values) if all(isinstance(value, str) for value in values) else ()
    if origin is typing.Union or origin is types.UnionType:
        non_none = [item for item in typing.get_args(annotation) if item is not type(None)]
        if len(non_none) == 1:
            return _literal_string_values(non_none[0])
    return ()


def _is_nullable_dict(annotation: object) -> bool:
    """Whether an annotated public mapping also admits JSON null."""
    if typing.get_origin(annotation) is typing.Annotated:
        annotation = typing.get_args(annotation)[0]
    origin = typing.get_origin(annotation)
    if origin is not typing.Union and origin is not types.UnionType:
        return False
    args = typing.get_args(annotation)
    non_none = [item for item in args if item is not type(None)]
    return type(None) in args and len(non_none) == 1 and type_tag(non_none[0]) == "dict"


_EMPTY_CODE = (lambda: None).__code__


def _parameter_hints(leaf: Callable) -> dict[str, typing.Any]:
    """A leaf's resolved annotations without its return annotation.

    The command table resolves every leaf when `commands` is imported, which every CLI start
    does. A return annotation can name a FastMCP class (`fastmcp_types.ToolResult`), and
    resolving it would import FastMCP into each start; no parameter needs it.
    """
    stand_in = types.FunctionType(_EMPTY_CODE, inspect.unwrap(leaf).__globals__)
    stand_in.__annotations__ = {
        name: value for name, value in getattr(leaf, "__annotations__", {}).items() if name != "return"
    }
    return typing.get_type_hints(stand_in, include_extras=True)


def derive_params(
    leaf: Callable, *, skip: int, positional: str | None = None
) -> tuple[Param, ...]:
    """Derive the declarative `Param` tuple from a leaf signature + docstring."""
    sig = inspect.signature(leaf)
    try:
        hints = _parameter_hints(leaf)
    except Exception:  # noqa: BLE001
        hints = {}
    helps = parse_args_help(leaf.__doc__)
    schema_descriptions = parse_args_help(leaf.__doc__, continuation="\n")
    params: list[Param] = []
    for p in list(sig.parameters.values())[skip:]:
        ann = hints.get(p.name, p.annotation)
        schema = next(
            (
                metadata.json_schema
                for metadata in typing.get_args(ann)[1:]
                if isinstance(metadata, WithJsonSchema)
            ),
            None,
        ) if typing.get_origin(ann) is typing.Annotated else None
        literal_values = _literal_string_values(ann)
        param_type = "nullable_dict" if schema and _is_nullable_dict(ann) else type_tag(ann)
        params.append(
            Param(
                name=p.name,
                type=param_type,
                required=p.default is inspect.Parameter.empty,
                help=helps.get(p.name, ""),
                cli_positional=(p.name == positional),
                choices=(
                    tuple(literal_values)
                    if literal_values
                    and all(isinstance(value, str) for value in literal_values)
                    else ()
                ),
                schema=schema,
                schema_description=schema_descriptions.get(p.name, "") if schema else "",
                schema_default=p.default if schema else inspect.Parameter.empty,
            )
        )
    return tuple(params)
