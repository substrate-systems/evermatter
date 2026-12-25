"""The read door's served flow: one owner's read, from the resolved principal to its receipt (design D10).

The MCP surface calls ``dispatch`` in place of ``writer_lease.invoke_command``. The engine reads, and this
module decides whether its reply may leave, with the worker's own functions: the terminal filter over the whole reply,
the release decision for each record live against the store, and the receipt. It holds the read gate from before the
engine reads until the receipt is committed, so no store transition runs in between.

One rule releases every reply. A record names each page that the reply shows or gives a number for, and is decided
here, after the engine read it. A page that only decides has no record: one that takes a place in a ranking, one that is
counted beside the listed ones, one that a chain did not reach. The same holds for what a search counts of a name that it
could not settle (``referents``: ``inactive``, ``type_mismatch``, ``omitted_candidate_count``), and for the lines of a
profile that a recall only counts (``expired``) or leaves out because its caller has them (``unchanged``). The governance
covers those. The engine answers only an
owner from whom nothing is withheld, or, for records, leaves out what the frame withholds. So the governance that the call
began under is compared before the reply leaves (``_recheck``), and a caller with rules gets no reply of the engine's.

Every other end is a ``Pass``: the worker answers, and nothing is recorded here. Nothing that decides a release is
kept from one request to the next (``_forget``), but for the access rules while the access file has a fault: then every
read is the worker's.
"""

from __future__ import annotations

import functools
import json
import logging
import threading
import time
import urllib.error
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from . import cli_ops, read_door, read_engine_client, read_gate, request_budget, runtime_state

log = logging.getLogger(__name__)

#: What the flow keeps of the request's budget for the filter, the release check and the receipt.
RELEASE_MS = 250
#: What a wait before the engine is asked leaves for the engine's own work.
ENGINE_MS = 250
#: How often a read looks whether the saves of its login are done.
SAVES_LOOK_SECONDS = 0.01
#: How long a receipt may wait for the receipt lock that the worker shares, and prepare its row.
RECEIPT_SECONDS = 0.1
#: The engine operation that answers each command, and arguments that name nothing, which ``prime`` asks with. A lookup's
#: arguments can ask for another one (``read_door_lookups.question``).
_OPERATIONS: dict[str, tuple[str, dict[str, Any]]] = {  # nosemgrep: ep-word-set -- the commands this protocol ports
    "read_memory": ("read", {"path": "evermatter://memory/00000000-0000-4000-8000-000000000000"}),
    "record_memory": ("records", {"action": "query", "collection": "evermatter-door-warm-up"}),
    "ask_memory": ("search", {"query": "evermatter-door-warm-up"}),
    "activate_context": ("recall", {"turn": "evermatter-door-warm-up"}),
    "browse_memory": ("browse", {"path": "evermatter-door-warm-up", "mode": "list"}),
    "query_dataset": ("dataset", {"path": "evermatter-door-warm-up.csv"}),
    "connect_memory": ("connect", {"operation": "resolve-entity", "name": "evermatter-door-warm-up"}),
    "inspect_source_url": ("address", {"url": "https://evermatter.invalid/door-warm-up"}),
    "review_memory": ("review", {"mode": "evolution", "path": "evermatter-door-warm-up"}),
    "review_item_context": ("review", {"ref": f"evermatter://review/{'0' * 24}"}),
    "compile_source": ("suggest", {"sources": ["evermatter-door-warm-up"]}),
    "manage_memory_file": ("lists", {"operation": "list", "path": "evermatter-door-warm-up"}),
    "schema_memory": ("registry_reads", {"operation": "history", "subject": "relations"}),
    "maintain_memory": ("curation", {"mode": "curation", "curation_action": "status", "run_id": "cur-20000101-000000000000"}),
    "viewer_map": ("map", {"max_nodes": 1}),
}
#: A name that no page has. The engine has to list the vault's folders before it can say so.
_NO_PAGE = {"path": "evermatter-door-warm-up"}
#: How many reads of it one start of the door may take. Each goes on where the time of the one before ran out.
LISTING_READS = 5
#: What ``invoke_command`` takes for a write's custody. A read has no use for them.
_DISPATCH_KEYWORDS = ("idempotency_key", "public_idempotency_key", "idempotency_principal_scope",  # nosemgrep: ep-word-set -- the dispatcher's own signature
                      "implicit_idempotency_scope", "mutation_request_id", "absorb_unkeyed")

_slots = threading.BoundedSemaphore(read_door.SLOTS)
#: A search, a recall or a lookup can hold a slot far longer than a page read does, so one slot is always left to the
#: other reads.
_long = threading.BoundedSemaphore(read_door.SLOTS - 1)
#: How long the second look of a comparison waits for its slots. With the budget of a copy it has to end before the ingress
#: stops waiting for the result (``read_door.SETTLE_SECONDS``).
REPEAT_SECONDS = 3.0


@dataclass(frozen=True)
class _Held:
    """What the reply was read under, which its release checks again: the gate's window and the lease that opened it,
    the connector configuration, the governance and the receipts of the Sources that another one replaced."""

    window: read_gate.Window
    lease: read_gate.Lease
    boundary: str
    governance: str
    corrections: tuple[tuple[int, ...] | None, frozenset[str]]


class Pass(cli_ops.OpError):
    """The worker answers this request. The caller never sees this error: ``Gate`` sends the reason instead."""

    fixed_terminal = True

    def __init__(self, reason: str) -> None:
        super().__init__("READ_DOOR_PASS", "the worker answers this request")
        self.reason = reason


def dispatch(command: Any, *injected: Any, **kwargs: Any) -> Any:
    """Serve one command, or raise ``Pass``."""
    from . import call_ledger
    from .governance import principal

    attempt = read_door.ATTEMPT.get()
    if attempt is None:
        raise Pass("not_dispatched")
    arguments = {name: value for name, value in kwargs.items() if name not in _DISPATCH_KEYWORDS}
    try:
        with principal.invocation_scope():
            _owners_read(attempt, command, arguments)
            with _slot(command.name, Path(injected[0])) as (window, lease):
                result = _serve(attempt, window, lease, command, Path(injected[0]), arguments)
    except Pass as passed:
        attempt.reason = passed.reason
        raise
    except request_budget.ReadBudgetExhausted:
        # It is no ``Exception``. A governance store that stays locked raises a kind of it.
        attempt.reason = "deadline"
        raise Pass("deadline") from None
    except BaseException as error:
        attempt.reason = fault(error)
        raise
    call_ledger.note_implementation("core")
    attempt.served = True
    return result


def hand_back(reason: str) -> None:
    """Give a read to the worker after all, when what the tool adds to the reply cannot be made here. Raises ``Pass``."""
    attempt = read_door.ATTEMPT.get()
    if attempt is not None:
        attempt.served, attempt.reason = False, reason
    raise Pass(reason)


def _asks(command: str) -> ModuleType | None:
    """The module that says what a search, a recall or a lookup asks beyond what a page read does."""
    from . import read_door_lookups, read_door_recall, read_door_search

    if command in read_door.LOOKUPS:
        return read_door_lookups
    return {read_door_search.COMMAND: read_door_search, read_door_recall.COMMAND: read_door_recall}.get(command)


def fault(error: BaseException) -> str:
    """What the status calls an error: the lease coordinator's by a name of their own, and any other ``error``."""
    if not isinstance(error, cli_ops.OpError) or error.code != "WRITER_COORDINATOR_UNAVAILABLE":
        return "error"
    refused = isinstance(error.__context__, urllib.error.HTTPError) and error.__context__.code in (401, 403)
    return "coordinator_refused" if refused else "coordinator_unavailable"


def _owners_read(attempt: read_door.Attempt, command: Any, arguments: dict[str, Any]) -> None:
    """Pass everything but a read that the owner asks of a command this door answers, in the way it answers it."""
    from . import commands, read_door_lookups
    from .governance import raw_protection
    from .governance.principal import effective_principal

    attempt.command = command.name
    modes = ("on", "shadow") if attempt.shadow or attempt.rehearsal else ("on",)
    if command.name not in read_door.commands_in(*modes) or not commands.invocation_is_read_only(command, arguments):
        raise Pass(read_door.NOT_A_READ)
    if not raw_protection.is_owner(effective_principal()):
        raise Pass("not_owner")
    attempt.owners = True
    if command.name in read_door.LOOKUPS:
        read_door_lookups.question(command.name, arguments)
    elif (asks := _asks(command.name)) is not None and (known := asks.known_refusal(arguments)):
        raise Pass(known)


@contextmanager
def _slot(command: str, root: Path) -> Iterator[tuple[read_gate.Window, read_gate.Lease]]:
    """One of the door's reader slots, with the read gate held shared until the block ends."""
    from . import foreground_signal
    from .read_door_process import DOOR

    attempt, asked = read_door.ATTEMPT.get(), time.monotonic()
    repeat = attempt is not None and attempt.repeat
    with ExitStack() as held:
        for slots in (_slots,) if _asks(command) is None else (_long, _slots):
            if not slots.acquire(timeout=max(0.0, asked + REPEAT_SECONDS - time.monotonic()) if repeat else 0.0):
                raise Pass("slots")
            held.callback(slots.release)
        if repeat:  # Nobody waits for this read, and its budget is for the read itself.
            attempt.started += time.monotonic() - asked
        lease = None if DOOR.link is None else DOOR.link.lease  # the newest one, after a wait
        if lease is None:
            raise Pass("no_lease")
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


def _refuses_file(answer: read_engine_client.EngineReply) -> bool:
    """Whether the worker refuses to hand out the whole file of this reply (`egress._attach_raw_content`). It scans the
    file as it is stored, which the engine states apart where the reply shows the file's links by title."""
    from .governance import scrubber

    content = None if isinstance(answer.reply, list) else answer.reply.get("content")
    return isinstance(content, str) and scrubber.scrub_text(answer.records[0].get("fragment") or content)[1]


def _shows_a_version_to_withhold(root: Path, reply: dict[str, Any]) -> bool:
    """Whether a read of a page's history shows a kept version that the worker leaves out."""
    from . import compiled_history

    kept = reply.get("revision_history")
    return kept is not None and not all(
        compiled_history.shown_admitted(root, revision, path=reply["path"], parent_ref=kept["parent_ref"])
        for revision in kept["revisions"])


def _serve(attempt: read_door.Attempt, window: read_gate.Window, lease: read_gate.Lease, command: Any, root: Path,
           arguments: dict[str, Any]) -> Any:
    from . import (
        call_ledger,
        published_admission,
        read_door_recall,
        read_door_search,
        source_corrections,
    )
    from .collection_store import ownership
    from .command_surface import mcp_request_id
    from .governance import companions, egress, receipts
    from .working_set_heat import _observed_client

    started = time.monotonic()
    _forget(root)
    records, search, recall = (command.name == name for name in (
        "record_memory", read_door_search.COMMAND, read_door_recall.COMMAND))
    asks = _asks(command.name)
    held = _Held(
        window, lease, read_engine_client.boundary_digest(root), read_engine_client.governance_digest(root),
        source_corrections.receipts_stamp(root))
    with ownership.read_scope(root) as owners:
        before = read_door_search.commits(root) if search and arguments.get("deep") else None
        answer = _ask(attempt, held, command, root, arguments, started)
        if recall:
            read_door_recall.told_once(attempt, root, answer, arguments.get("session"))
        coverage = _coverage(root, answer.reply, arguments) if records else {}
        filtering = time.monotonic()
        paths = list(dict.fromkeys(record["path"] for record in answer.records))
        # What the caller would see of a page that must not leave. A search names many pages, and shows some beside a hit.
        shown = read_door_search.hits(answer) if search else paths
        with (
            egress.disclosure_boundary(root, command.name) as collector, published_admission.deciding(),
            companions.request_byte_proofs(),
            _store_view(root) if records and paths else _owned_pages(root) if asks is not None else nullcontext(),
        ):
            with published_admission.deciding(own=True), nullcontext() if records else _page_view(root):
                withheld = (_withheld(root, paths, whole=records) if asks is None
                            else asks.withheld(root, answer, command.name, arguments) if command.name in read_door.LOOKUPS
                            else asks.withheld(root, answer))
                replaced = [] if records or asks or withheld else _replaced(root, answer.reply, paths, held.corrections[1])
                if withheld or replaced:
                    # The mark of a page that the worker refuses for the same reason (`_withheld_page_refusal`), or that
                    # its search drops (`op_find`).
                    attempt.kept_back = {read_door.mark({"kind": read_door.WITHHELD, "path": path}): "withheld $.records[]"
                                         for path in withheld or replaced if path in shown}
                    raise Pass("withheld" if withheld else "links_to_replaced")
                if not records and asks is None and _shows_a_version_to_withhold(root, answer.reply):
                    # The worker leaves that version out.
                    raise Pass("scrubbed")
                reply = read_door_search.packed(root, answer, shown, arguments, before) if search else answer.reply
                with egress.decided_slots(_decided(reply, paths)) if records else nullcontext():
                    result = egress.postfilter(command.name, reply, root, request_kwargs=arguments)
            owners.finish()
            if attempt.shadow or attempt.sampled:
                attempt.kept_back = read_door.filtered(reply, result)
                attempt.lets_go = read_door_recall.let_go(answer) if recall else None
            # The suggestion of links is the one reply that is a list, and its refusal is none.
            if not isinstance(result, (dict, list)) or "error" in result:
                # A refusal is worded, logged and timed by the worker.
                raise Pass("refused")
            if not answer.records and not records and asks is None:
                # Nothing names what the reply holds, so nothing here could decide its release.
                raise Pass("unrecorded")
            if not records and _refuses_file(answer):
                # The worker marks the page as one that it withholds.
                attempt.kept_back = {
                    read_door.mark({"kind": read_door.WITHHELD, "path": reply["path"]}): "withheld $.content"}
                raise Pass("scrubbed")
            if result != reply and isinstance(reply, dict) and (
                    reply.get("truncated") is True
                    # nosemgrep: ep-lexical-intent -- a closed list of actions of the tool
                    or arguments.get("action") == "find_title" or "content" in reply):
                # What follows a cut is counted from the rows as they were read, so the worker cuts its own. It also
                # releases the rows of a title by another rule than this filter's, and a masked file is no whole file.
                raise Pass("scrubbed")
            if coverage:
                result = {**coverage, **result}
            if _reply_bytes(result) > read_door.REPLY_BYTES:
                raise Pass("reply_too_large")
            attempt.timings["filter"] = (time.monotonic() - filtering) * 1000

            receipt = time.monotonic()
            allowance = request_budget.ReadCheckpoint(
                request_budget.RequestBudget(seconds=RECEIPT_SECONDS), bound_disclosure=True)
            # First, so that a pass writes no receipt at all; then again inside each append (`_checked_write`).
            _recheck(attempt, held, root)
            if attempt.rehearsal:
                raise Pass("rehearsed")
            try:
                with request_budget.checking(allowance):
                    if attempt.shadow:
                        # The worker writes this read's receipt. Its lock is taken for the time that takes.
                        egress.emit_boundary_receipt(collector, write=attempt.note_receipt)
                        with receipts._receipt_lock(root):  # noqa: SLF001 - the append's own lock
                            _recheck(attempt, held, root)
                    else:
                        egress.emit_boundary_receipt(collector, write=_checked_write(attempt, held, root))
            except (egress.ReceiptUnavailableError, receipts.ReceiptError, request_budget.ReadBudgetExhausted):
                raise Pass("receipt") from None
            attempt.timings["receipt"] = (time.monotonic() - receipt) * 1000
            call_ledger.note_released_items(egress.released_item_count(collector, result))
    intents = answer.intents
    if recall:
        # Its claims are made.
        intents = [intent for intent in intents if intent["kind"] == "query_log"]
        if not attempt.shadow:
            receipts_left = [intent for intent in attempt.intents if intent["kind"] == "receipt"]
            attempt.noted = [*receipts_left, *intents] if attempt.sampled else None
            read_door_recall.leave(attempt, root, arguments, result)
            intents = []
    request_id, client = mcp_request_id(), _observed_client()
    attempt.intents.extend({**intent, "request_id": request_id, "client": client} for intent in intents)
    return result


def _checked_write(attempt: read_door.Attempt, held: _Held, root: Path) -> Callable[..., None]:
    """Write a receipt of the reply once the release check holds under the receipt lock, however long the wait for that
    lock was. A sample's receipt is also noted, for the comparison with the worker's read.

    The check goes with every receipt. ``egress`` would put it on the receipt of a page alone, and without a policy the
    only one due says that a credential was masked. The check's time counts against the receipt's own deadline.
    """
    from .governance import receipts

    def write(vault_root: Path, **event: Any) -> None:
        receipts.append_event(vault_root, **event, admit=lambda: _recheck(attempt, held, root))
        if attempt.sampled:
            attempt.note_receipt(vault_root, **event)

    return write


def _reply_bytes(result: Any) -> int:
    """How long the MCP reply around ``result`` is, but for a notice: it carries the result, and the result's text."""
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
    return len(text.encode()) + len(json.dumps(text, ensure_ascii=False).encode())


def _withheld(root: Path, paths: list[str], *, whole: bool) -> list[str]:
    """The pages and collections that a reply came from and that may not leave now. Records leave ``whole`` or not at
    all: the engine never shortens one."""
    from .governance import egress
    from .governance.principal import effective_principal

    if whole:
        released = egress.full_release_among(root, paths)
        return [path for path in paths if path not in released]
    levels = [egress.release_level_for(root, path, principal=effective_principal(), record=False) for path in paths]
    return [path for path, level in zip(paths, levels, strict=True) if level is None or level < egress.RELEASE_FLOOR]


def _replaced(root: Path, reply: dict[str, Any], paths: list[str], ids: frozenset[str]) -> list[str]:
    """The Sources that a correction replaced among the pages that a page links. The engine shows their titles, and
    Python leaves such a link as it is stored. Each page's own id decides, so this process needs no index for it.
    ``ids`` name what was replaced when the read began, and the release check finds one that was replaced since."""
    from . import source_corrections

    if not ids:
        return []
    silence = source_corrections.Silence(ids, unplaced=ids, root=root)
    return [path for path in paths if path != reply.get("path") and silence.covers(path)]


def _decided(reply: dict[str, Any], paths: list[str]) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """The members in which a records reply names the collections and the sources that it came from. ``_withheld``
    decided these paths, so the filter leaves these members alone, as it does in the worker for a collection that the
    store owns. The engine serves no other."""
    for member, name in (("source_versions", "path"), ("collections", "manifest_path")):
        for index, row in enumerate(reply.get(member) or ()):
            if row.get(name) in paths:
                yield (member, index, name), row[name]


def _recheck(attempt: read_door.Attempt, held: _Held, root: Path) -> None:
    """The release check (D10): the store, the writer, the connector configuration, the governance and the replaced
    Sources are still the ones that the reply was read under, and nothing is withheld from the caller."""
    from . import source_corrections
    from .governance import policy, raw_protection
    from .governance.principal import effective_principal
    from .read_door_process import DOOR

    # The lease is renewed while a request runs; a renewal for another writer is not this window's.
    current = DOOR.link.lease
    if current is None or current.fencing_token != held.lease.fencing_token or not held.window.admits(current):
        raise Pass("gate_moved")
    if read_engine_client.boundary_digest(root) != held.boundary:
        raise Pass("configuration_moved")
    with policy.outside_request_policy_snapshot():
        if read_engine_client.governance_digest(root) != held.governance:
            raise Pass("governance_moved")
    # The engine names and quotes no replaced Source, and reads once per request which ones those are.
    if source_corrections.receipts_stamp(root) != held.corrections:
        raise Pass("corrections_moved")
    # The engine asked this too, but an owner's session can end while it reads.
    if not raw_protection.has_unrestricted_access(root, effective_principal()):
        raise Pass("governance_moved")
    if attempt.remaining_ms() <= 0:
        raise Pass("budget")


def _coverage(root: Path, reply: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """What leads a query reply on a connected collection, as ``source_refresh.with_coverage`` words it. A read's first
    page says how complete the collection is, which the worker computes from its store."""
    from . import source_refresh

    # nosemgrep: ep-word-membership -- the one action whose reply carries coverage
    if arguments.get("action") != "query" or source_refresh.connected_source(root, reply) is None:
        return {}
    if not arguments.get("continuation"):
        raise Pass("coverage")
    return {"coverage": source_refresh.ON_FIRST_PAGE}


def _ask(attempt: read_door.Attempt, held: _Held, command: Any, root: Path, arguments: dict[str, Any],
         started: float) -> read_engine_client.EngineReply:
    """The engine's answer to one read of the owner's, or ``Pass``."""
    from . import (
        deferred_index,
        read_door_lookups,
        read_door_recall,
        read_door_search,
        read_engine_recall_day,
    )
    from .collection_store import connection
    from .governance.principal import effective_principal

    engine = read_engine_client.client()
    if engine is None:
        raise Pass("engine_off")
    more: list[str] = []
    operation, _ = _OPERATIONS[command.name]
    defaults = _defaults(command.name)
    given = {name: value for name, value in arguments.items() if name not in defaults or value != defaults[name]}
    reserved_ms = RELEASE_MS + engine.hard_bound_ms
    digests = {"connector_boundary": held.boundary, "governance": held.governance}
    answers = None
    if command.name in read_door.LOOKUPS:
        operation, args = read_door_lookups.question(command.name, given)
        looked, more = read_door_lookups.frame_state(operation, args, root)
        state = {**_read_state(root), **looked}
    elif command.name != "record_memory":
        if command.name == read_door_search.COMMAND:
            given.pop("deep", None)  # the engine finds the hits, and `packed` adds their pack
        args, state = _page_frame(command, root, given)
        if _asks(command.name) is not None:
            # A recall searches too.
            state["search"], more = read_door_search.frame_state(root)
        if command.name == read_door_recall.COMMAND:
            state["recall"], files = read_door_recall.frame_state(root, args)
            more, answers = [*more, *files], read_engine_recall_day.answers(root, args.get("purpose"))
    else:
        waits_until = time.monotonic() + (attempt.remaining_ms() - reserved_ms - ENGINE_MS) / 1000
        args, state = _records_frame(root, given, waits_until)
    store = connection.store_path(root)
    # A name can lie in a folder beside the store, and the engine opens each by the name that its part of the state says.
    files = {name: read_engine_client.file_identity(store.parent / name)
             for name in (store.name, deferred_index.store_path(root).name, *more) if (store.parent / name).exists()}
    budget = attempt.remaining_ms() - reserved_ms
    if budget <= 0:
        raise Pass("budget")
    who = read_engine_client.principal_frame(root, effective_principal())
    asked = time.monotonic()
    attempt.timings["frame"] = (asked - started) * 1000
    answer = engine.request(
        operation, args, principal=who,
        # The engine reads until its reply grace before this budget. The door itself waits only as long as it says.
        budget_ms=int(budget) + read_engine_client.REPLY_GRACE_MS, wait_ms=int(budget) + engine.hard_bound_ms,
        guard_reserve_ms=0,
        store={
            "root": str(store.parent), "store_id": held.window.store_id, "instance_id": held.window.instance_id,
            "gate": read_gate.frame_paths(root, runtime_state.worker_directory()), "files": files,
        },
        digests=digests, state=state, answer=answers, rehearsal=attempt.rehearsal,
    )
    if answer.status == "fallback":
        raise Pass(answer.reason or "engine_gone")
    attempt.timings["engine"] = (time.monotonic() - asked) * 1000
    if not answer.served:
        raise Pass(answer.reason or "engine_error")
    return answer


@functools.cache
def _defaults(name: str) -> dict[str, Any]:
    """What the MCP surface passes for each argument of a command that its caller left out."""
    from . import command_surface, commands

    command = next(command for command in commands.product_commands_for("mcp") if command.name == name)
    return command_surface.mcp_call_arguments(command, 1, {})


def _page_frame(command: Any, root: Path, given: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The arguments and the state that the engine reads a page by."""
    from . import public_surface, read_engine_unit_state

    try:
        tool, public = public_surface.public_surface().spell(command.name, given)
    except ValueError:
        tool, public = None, {}
    if tool != _tool(command.name):
        raise Pass("args_unported")
    return public, _read_state(
        root, units=read_engine_unit_state.wanted(public), history=public.get("part") == "history")


def _read_state(root: Path, **parts: bool) -> dict[str, Any]:
    """The frame's ``state.read``, which every read but one of records carries."""
    from . import capabilities

    surface = capabilities.current_active_surface()
    return {"read": read_engine_client.read_frame_state(
        root, surface_kind="mcp" if surface is None else surface.surface, **parts)}


def _records_frame(root: Path, given: dict[str, Any], waits_until: float) -> tuple[dict[str, Any], dict[str, Any]]:
    """The arguments and the state that the engine reads records by. ``waits_until`` ends every wait, and Python then
    answers: the engine gives a whole answer or none."""
    from .collection_store import runtime
    from .command_surface import serves_no_rendered

    while saves := runtime.owed_to_request(root, given.get("collection")):
        if time.monotonic() >= waits_until:
            raise Pass("saves_pending")
        time.sleep(SAVES_LOOK_SECONDS)
    if saves is None:
        raise Pass("saves_unknown")
    listed = given == {"action": "inspect"}
    with _store_view(root) if listed else nullcontext():
        return given, {"records": read_engine_client.records_frame_state(
            root, given, flat=serves_no_rendered(), pending_saves=saves,
            unreflected=_unreflected(root, waits_until) if listed else None)}


def _unreflected(root: Path, until: float) -> dict[str, int | None]:
    """How many notes each collection of a list waits for."""
    budget = request_budget.RequestBudget(seconds=until - time.monotonic())
    try:
        with request_budget.checking(request_budget.ReadCheckpoint(budget)):
            return read_engine_client.unreflected_counts(root)
    except request_budget.ReadBudgetExhausted:
        raise Pass("deadline") from None


@contextmanager
def _store_view(root: Path) -> Iterator[None]:
    """Bind the store's last commit for this process's own reads, as the worker binds it beside its store thread.

    Python reads the store for a list of collections (which files the store owns, and which notes wait for a row), and
    to decide the release of a collection that the store owns."""
    with _store_reader(root) as bound, bound():
        yield


@contextmanager
def _store_reader(root: Path) -> Iterator[Callable[[], AbstractContextManager[Any]]]:
    """One opened reader of the store, and what binds its last commit. The door has no writer to share anything with, so
    nothing of one is shown."""
    from .collection_store import connection, governance, preview

    path = connection.store_path(root)
    try:
        opened = connection.store_reader(path)
    except connection.CollectionStoreError:
        raise Pass("store_closed") from None
    with opened as reader:
        alone = SimpleNamespace(
            kept_projections=governance.KeptProjections(path), _inspection_identity=object(),
            import_proofs={}, import_blocked={}, import_telemetry={}, row_heads={})
        yield lambda: preview.preview_store(
            root, connection.SnapshotHandle(path, reader, alone, derived=False, own_reader=True), production=True)


class _Beside:
    """Decides a page that the collection store owns where the worker asks its store server: in a read of its own, over
    the store's last commit. The rest of the reply is decided with no store bound, as the worker does."""

    def __init__(self, root: Path, held: ExitStack) -> None:
        self._root, self._held, self._bound = root, held, None

    def read_beside(self, work: Callable[[], Any], **_how: Any) -> Any:
        if self._bound is None:
            self._bound = self._held.enter_context(_store_reader(self._root))
        with self._bound():
            return work()

    def missed_read(self) -> BaseException:
        # The worker withholds what it had no time to decide. The door gives no such reply.
        raise Pass("budget")


@contextmanager
def _owned_pages(root: Path) -> Iterator[None]:
    """Decide the collections that a search, a recall or a lookup names. No store server runs in this process, and without one
    each page that the store owns counts as withheld."""
    from .collection_store import runtime

    with ExitStack() as held:
        token = runtime.READER_BESIDE.set(_Beside(root, held))
        try:
            yield
        finally:
            runtime.READER_BESIDE.reset(token)


@contextmanager
def _page_view(root: Path) -> Iterator[None]:
    """Decide the release of a page and of every page that it links over one opened store, as a request of the worker
    does. Otherwise each of them opens the store again."""
    from .collection_store import connection
    from .vault_store import mode, read

    with ExitStack() as held:
        try:
            if mode.store_mode_for_reads(root):
                held.enter_context(read.pinned(root, held.enter_context(read.snapshot(root))))
        except connection.CollectionStoreError:
            raise Pass("store_closed") from None
        yield


def _tool(command: str) -> str:
    """The public tool that carries the reads of ``command`` this door serves."""
    from .public_surface import public_surface

    return public_surface().spell(command, _OPERATIONS[command][1])[0]


def _calls(command: str) -> list[str]:
    """The public calls that ask for ``command``, as ``read_door.Routes`` names them. The public read tool carries each
    operation of a lookup, also those that the engine does not answer, so that the shadow counts them. The lists that
    wait for a review have a public tool of their own."""
    from .public_surface import DOORS, public_surface
    from .public_tools import TOOLS

    if command not in read_door.LOOKUPS:
        return [_tool(command)]
    reads = DOORS["read"]
    alone = [tool.name for tool in TOOLS.values() if tool.effect == "read" and command in dict(tool.claims)]
    return [*alone, *(f"{reads} {operation.name}" for operation in public_surface().doors[reads].values()
                      if operation.command == command)]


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


def prime() -> str | None:
    """Rehearse the flow for each command, on a name nothing holds. Raises ``Pass`` while something that
    every request needs is not there: the lease, the gate or the engine. Gives what became of the engine's folder
    listing (``_list_folders``), or None without a command that needs one."""
    from . import commands, vault
    from .governance import principal

    root = vault.resolve_vault()
    ready = {command.name: command for command in commands.product_commands_for("mcp")}

    def rehearse(name: str, arguments: dict[str, Any]) -> tuple[read_door.Attempt, Pass]:
        attempt = read_door.Attempt(rehearsal=True)
        token = read_door.ATTEMPT.set(attempt)
        try:
            with principal.request_scope(principal.owner_principal(surface="mcp")):
                dispatch(ready[name], root, **arguments)
        except Pass as passed:
            return attempt, passed
        finally:
            read_door.ATTEMPT.reset(token)
        raise AssertionError("a rehearsal ends as a pass")

    warmed = read_door.commands_in("on", "shadow")
    for name in warmed:
        attempt, passed = rehearse(name, _OPERATIONS[name][1])
        # Any other answer of the engine's stands until the vault or the release changes, so it is no reason to wait.
        if "engine" not in attempt.timings or passed.reason == "store_closed":
            raise passed
    if "record_memory" in warmed:
        # A list also decides the release of a stored collection, which is slow the first time. Its own end is no
        # reason to wait: a vault may hold more collections than one request can list.
        try:
            rehearse("record_memory", {"action": "inspect"})
        except Exception:  # noqa: BLE001 - only a warm-up; a request that fails so goes to the worker
            log.warning("the read door could not rehearse a list of collections", exc_info=True)
    if "read_memory" not in warmed:
        return None
    return _list_folders(lambda: rehearse("read_memory", _NO_PAGE)[1].reason)


def _list_folders(read: Callable[[], str]) -> str | None:
    """Have the engine list the vault's folders, so that no caller waits for it. ``warmed`` once it keeps them all, else
    what the engine says of its listing: ``unfinished`` where the reads ran out first, or where a folder ends each walk.
    An engine that keeps none walks for each read, so it gets one at most. None when it could not be asked."""
    try:
        engine = read_engine_client.client()
        for _ in range(LISTING_READS):
            if engine.listing() == "walks":
                break
            if read() != "deadline":
                break
        listing = engine.listing()
    except Exception:  # noqa: BLE001 - only a warm-up; the first read that needs the listing makes it
        log.warning("the read door could not have the vault's folders listed", exc_info=True)
        return None
    return "warmed" if listing == "kept" else listing


def routes(held_over: Collection[str] = ()) -> read_door.Routes:
    """The public tools whose calls the door serves. No REST path is among them, so a recall over REST stays with the
    worker, although the engine would answer it. The commands ``held_over`` from an earlier release run in the shadow."""
    return read_door.Routes(
        {call: command for command in read_door.commands_in("on") if command not in held_over for call in _calls(command)})


def shadowed(held_over: Collection[str] = ()) -> read_door.Routes:
    """The requests this door wants copies of. The REST paths are among them, so that the shadow counts the reads that
    the door does not serve there."""
    commands = [*read_door.commands_in("shadow"), *held_over]
    return read_door.Routes(
        {call: command for command in commands for call in _calls(command)},
        {f"/api/{name}": command for command in commands
         for name in (command, *(() if command in read_door.LOOKUPS else (_tool(command),)))})


def unserved_surface(name: str, arguments: dict[str, Any]) -> str:
    """Why the engine does not answer a REST request: the surface, or because it asks for no read at all."""
    from . import commands

    command = next(command for command in commands.product_commands_for("mcp") if command.name == name)
    return "surface" if commands.invocation_is_read_only(command, arguments) else read_door.NOT_A_READ
