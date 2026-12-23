"""The read door's served flow: one owner's read, from the resolved principal to its receipt (design D4 and D12).

The MCP and REST surfaces call ``dispatch`` in place of ``writer_lease.invoke_command``. The engine reads, and this
module decides whether its reply may leave, with the worker's own functions: the terminal filter over the whole reply,
the release decision for each record live against the store, and the receipt. It holds the read gate from before the
engine reads until the receipt is committed, so no store transition runs in between.

Every other end is a ``Pass``: the worker answers, and nothing is recorded here. Nothing that decides a release is
kept from one request to the next (``_forget``).
"""

from __future__ import annotations

import inspect
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import cli_ops, read_door, read_engine_client, read_gate, runtime_state

#: What the flow keeps of the request's budget for the filter, the release check and the receipt.
RELEASE_MS = 250
#: How long a receipt may wait for the receipt lock that the worker shares, and prepare its row.
RECEIPT_SECONDS = 0.1
#: The engine operation that answers each command, and arguments that name nothing, which ``prime`` asks with.
_OPERATIONS: dict[str, tuple[str, dict[str, Any]]] = {  # nosemgrep: ep-word-set -- the commands this protocol ports
    "read_memory": ("read", {"path": "evermatter://memory/00000000-0000-4000-8000-000000000000"}),
    "record_memory": ("records", {"action": "query", "collection": "evermatter-door-warm-up"}),
}
#: What ``invoke_command`` takes for a write's custody. A read has no use for them.
_DISPATCH_KEYWORDS = ("idempotency_key", "public_idempotency_key", "idempotency_principal_scope",  # nosemgrep: ep-word-set -- the dispatcher's own signature
                      "implicit_idempotency_scope", "mutation_request_id", "absorb_unkeyed")

_slots = threading.BoundedSemaphore(read_door.SLOTS)


class Pass(cli_ops.OpError):
    """The worker answers this request. The caller never sees this error: ``Gate`` sends the reason instead."""

    fixed_terminal = True

    def __init__(self, reason: str) -> None:
        super().__init__("READ_DOOR_PASS", "the worker answers this request")
        self.reason = reason


def dispatch(command: Any, *injected: Any, **kwargs: Any) -> dict[str, Any]:
    """Serve one command, or raise ``Pass``."""
    from .governance import principal

    attempt = read_door.ATTEMPT.get()
    if attempt is None:
        raise Pass("not_dispatched")
    arguments = {name: value for name, value in kwargs.items() if name not in _DISPATCH_KEYWORDS}
    try:
        with principal.invocation_scope(), _slot(Path(injected[0])) as window:
            result = _serve(attempt, window, command, Path(injected[0]), arguments)
    except Pass as passed:
        attempt.reason = passed.reason
        raise
    except Exception:
        attempt.reason = "error"
        raise
    attempt.served = True
    return result


@contextmanager
def _slot(root: Path) -> Iterator[tuple[read_gate.Window, read_gate.Lease]]:
    """One of the door's reader slots, with the read gate held shared until the block ends."""
    from . import foreground_signal
    from .read_door_process import DOOR

    lease = None if DOOR.link is None else DOOR.link.lease
    if lease is None:
        raise Pass("no_lease")
    if not _slots.acquire(blocking=False):
        raise Pass("slots")
    try:
        runtime_dir = runtime_state.worker_directory()
        opened = time.monotonic()
        DOOR.window_opened(opened)
        try:
            with (foreground_signal.flight(root, runtime_dir),
                  read_gate.window(root, runtime_dir, lease) as window):
                if window is None:
                    raise Pass("gate_closed")
                yield window, lease
        finally:
            DOOR.window_closed(opened)
    finally:
        _slots.release()


def _serve(attempt: read_door.Attempt, held: Any, command: Any, root: Path, arguments: dict[str, Any]) -> dict[str, Any]:
    from . import call_ledger, published_admission, request_budget
    from .collection_store import ownership
    from .command_surface import mcp_request_id
    from .governance import companions, egress
    from .governance.principal import effective_principal
    from .working_set_heat import _observed_client

    _forget(root)
    signature = read_engine_client.boundary_digest(root)
    answer = _ask(attempt, held[0], signature, command, root, arguments)
    filtering = time.monotonic()
    with (
        ownership.read_scope(root) as owners, egress.disclosure_boundary(root, command.name) as collector,
        published_admission.deciding(), companions.request_byte_proofs(),
    ):
        with published_admission.deciding(own=True):
            result = egress.postfilter(command.name, answer.reply, root, request_kwargs=arguments)
            who = effective_principal()
            for record in answer.records:
                level = egress.release_level_for(root, record["path"], principal=who, record=False)
                if level is None or level < egress.RELEASE_FLOOR:
                    raise Pass("withheld")
        owners.finish()
        if not isinstance(result, dict) or "error" in result:
            # A refusal is worded, logged and timed by the worker.
            raise Pass("refused")
        if not answer.records:
            # Nothing names what the reply holds, so nothing here could decide its release.
            raise Pass("unrecorded")
        attempt.timings["filter"] = (time.monotonic() - filtering) * 1000

        @contextmanager
        def admit() -> Iterator[None]:
            _recheck(attempt, held, signature, root)
            yield

        receipt = time.monotonic()
        allowance = request_budget.ReadCheckpoint(
            request_budget.RequestBudget(seconds=RECEIPT_SECONDS), bound_disclosure=True)
        # First, so that a pass writes no receipt at all; then again inside the append, under the receipt lock.
        _recheck(attempt, held, signature, root)
        try:
            with request_budget.checking(allowance):
                egress.emit_boundary_receipt(collector, admit=admit)
        except (egress.ReceiptUnavailableError, request_budget.ReadBudgetExhausted):
            raise Pass("receipt") from None
        attempt.timings["receipt"] = (time.monotonic() - receipt) * 1000
        call_ledger.note_released_items(egress.released_item_count(collector, result))
    request_id, client = mcp_request_id(), _observed_client()
    attempt.intents.extend({**intent, "request_id": request_id, "client": client} for intent in answer.intents)
    return result


def _recheck(attempt: read_door.Attempt, held: Any, signature: str, root: Path) -> None:
    """The release check (D4.3): the store, the writer and the connector configuration are still the window's."""
    from .read_door_process import DOOR

    window, lease = held
    # The lease is renewed while a request runs; a renewal for another writer is not this window's.
    current = DOOR.link.lease
    if current is None or current.fencing_token != lease.fencing_token or not window.admits(current):
        raise Pass("gate_moved")
    if read_engine_client.boundary_digest(root) != signature:
        raise Pass("configuration_moved")
    if attempt.remaining_ms() <= 0:
        raise Pass("budget")


def _ask(attempt: read_door.Attempt, window: read_gate.Window, signature: str, command: Any, root: Path,
         arguments: dict[str, Any]) -> read_engine_client.EngineReply:
    """The engine's answer to one read of the owner's, or ``Pass``."""
    from . import capabilities, commands, deferred_index, public_surface
    from .collection_store import connection
    from .governance import raw_protection
    from .governance.principal import effective_principal

    if command.name not in read_door.served_commands() or not commands.invocation_is_read_only(command, arguments):
        raise Pass("not_a_read")
    who = effective_principal()
    if not raw_protection.is_owner(who):
        raise Pass("not_owner")
    engine = read_engine_client.client()
    if engine is None:
        raise Pass("engine_off")
    operation, _ = _OPERATIONS[command.name]
    defaults = {name: field.default for name, field in inspect.signature(command.leaf).parameters.items()}
    given = {name: value for name, value in arguments.items() if name not in defaults or value != defaults[name]}
    try:
        tool, public = public_surface.public_surface().spell(command.name, given)
    except ValueError:
        tool, public = None, {}
    if tool != _tool(command.name):
        raise Pass("args_unported")
    surface = capabilities.current_active_surface()
    store = connection.store_path(root)
    files = {path.name: read_engine_client.file_identity(path)
             for path in (store, deferred_index.store_path(root)) if path.exists()}
    budget = attempt.remaining_ms() - RELEASE_MS - engine.hard_bound_ms
    if budget <= 0:
        raise Pass("budget")
    asked = time.monotonic()
    answer = engine.request(
        operation, public,
        principal=read_engine_client.principal_frame(root, who),
        budget_ms=int(budget), guard_reserve_ms=0,
        store={
            "root": str(store.parent), "store_id": window.store_id, "instance_id": window.instance_id,
            "gate": read_gate.frame_paths(root, runtime_state.worker_directory()), "files": files,
        },
        digests={"connector_boundary": signature},
        state={"read": read_engine_client.read_frame_state(
            root, surface_kind="mcp" if surface is None else surface.surface)},
    )
    if answer.status == "fallback":
        raise Pass(answer.reason or "engine_gone")
    attempt.timings["engine"] = (time.monotonic() - asked) * 1000
    if not answer.served:
        raise Pass(answer.reason or "engine_error")
    return answer


def _tool(command: str) -> str:
    """The public tool that carries the reads of ``command`` this door serves."""
    from .public_surface import public_surface

    return public_surface().spell(command, _OPERATIONS[command][1])[0]


def _forget(root: Path) -> None:
    """Drop every governance input an earlier request left in this process. The worker's own writes clear these in
    the worker; nothing tells the door, so it asks again for each request."""
    from .governance import (
        admission_memo,
        connector_boundary,
        egress,
        membership,
        page_admission,
        policy,
    )

    policy.forget(root)
    membership.clear_memo()
    page_admission.forget_scopes(root)
    admission_memo.forget(root)
    egress.clear_decision_memo()
    connector_boundary.forget()


# -- warming ----------------------------------------------------------------------------------------------------


def prime() -> None:
    """Run the flow once for each served command, on a name nothing holds. Raises ``Pass`` while something that
    every request needs is not there: the lease, the gate or the engine."""
    from . import commands, vault
    from .governance import principal

    root = vault.resolve_vault()
    ready = {command.name: command for command in commands.product_commands_for("mcp")}
    for name in read_door.served_commands():
        attempt = read_door.Attempt()
        token = read_door.ATTEMPT.set(attempt)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                dispatch(ready[name], root, **_OPERATIONS[name][1])
        except Pass as passed:
            # Any other answer of the engine's stands until the vault or the release changes, so it is no reason to wait.
            if "engine" not in attempt.timings or passed.reason == "store_closed":
                raise
        finally:
            read_door.ATTEMPT.reset(token)


def routes() -> read_door.Routes:
    served = read_door.served_commands()
    return read_door.Routes(
        tools=frozenset(_tool(name) for name in served), paths=frozenset(f"/api/{name}" for name in served))
