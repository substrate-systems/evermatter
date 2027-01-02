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

Every other end is a ``Pass``: the worker answers, and nothing is recorded here. Three things that decide a release are
kept from one request to the next (``_forget``, design D10): the access rules while the access file has a fault, when
every read is the worker's, the names of the vault's files, and the list of its private files.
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
from dataclasses import dataclass, replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

from . import (
    cli_ops,
    read_door,
    read_engine_client,
    read_gate,
    request_budget,
    runtime_state,
    state_paths,
)

log = logging.getLogger(__name__)

#: What the flow keeps of the request's budget for the filter, the release check and the receipt.
RELEASE_MS = 250
#: The names with parts of their own: ``RELEASE_MS``, and in place of ``read_door.ENGINE_LATE_MS`` how long past its
#: part of the budget the engine may answer. The usual ones alone would use up so short a budget.
_PARTS_MS = {read_door.RECALL_REST: (100, 50)}
#: What a wait before the engine is asked leaves for the engine's own work.
ENGINE_MS = 250
#: How many pages are decided between two looks at the time.
RELEASE_PAGES = 50
#: How often a read looks whether the saves of its login are done.
SAVES_LOOK_SECONDS = 0.01
#: How long a receipt may wait for the receipt lock that the worker shares, and prepare its row.
RECEIPT_SECONDS = 0.1
#: The engine operation that answers each command, and arguments that name nothing, which ``prime`` asks with.
_OPERATIONS: dict[str, tuple[str, dict[str, Any]]] = {  # nosemgrep: ep-word-set -- the commands this protocol ports
    "read_memory": ("read", {"path": "evermatter://memory/00000000-0000-4000-8000-000000000000"}),
    "record_memory": ("records", {"action": "query", "collection": "evermatter-door-warm-up"}),
    "ask_memory": ("search", {"query": "evermatter-door-warm-up"}),
    "activate_context": ("recall", {"turn": "evermatter-door-warm-up"}),
}
#: A name that no page has. The engine has to list the vault's folders before it can say so.
_NO_PAGE = {"path": "evermatter-door-warm-up"}
#: How many reads of it one start of the door may take. Each goes on where the time of the one before ran out.
LISTING_READS = 5
#: What ``invoke_command`` takes for a write's custody. A read has no use for them.
_DISPATCH_KEYWORDS = ("idempotency_key", "public_idempotency_key", "idempotency_principal_scope",  # nosemgrep: ep-word-set -- the dispatcher's own signature
                      "implicit_idempotency_scope", "mutation_request_id", "absorb_unkeyed")


class _Places:
    """The door's reader places. A search or a recall holds one far longer than a page read does, and so may what nobody
    waits for: a copy or a rehearsal. Those share all places but one, which is always left to the other reads.

    The second look at a wrong reply waits for its place. No read that comes meanwhile takes that place."""

    def __init__(self, places: int) -> None:
        self._free, self._long, self._waiting = places, places - 1, 0
        self._changed = threading.Condition()

    def take(self, *, long: bool, wait_s: float = 0) -> bool:
        with self._changed:
            if wait_s:
                self._waiting += 1
                try:
                    taken = self._changed.wait_for(lambda: self._free > 0 and self._long > 0, wait_s)
                finally:
                    self._waiting -= 1
            else:
                # While a long read holds a place, the one that waits gets that one.
                spare = self._free - (self._waiting if self._long else 0)
                taken = spare > 0 and (not long or self._long > self._waiting)
            if taken:
                self._free -= 1
                self._long -= long
            return taken

    def give_back(self, *, long: bool) -> None:
        with self._changed:
            self._free += 1
            self._long += long
            self._changed.notify_all()


_places = _Places(read_door.SLOTS)


@dataclass(frozen=True)
class _Held:
    """What the reply was read under, which its release checks again: the gate's window and the lease that opened it,
    the connector configuration, the governance and the receipts of the Sources that another one replaced."""

    window: read_gate.Window
    lease: read_gate.Lease
    boundary: str
    governance: str
    corrections: tuple[tuple[int, ...] | None, frozenset[str]]
    cell_origin: Any = None
    observed_custody: bool = False
    faces: tuple[tuple[int, ...] | None, ...] | None = None


class Pass(cli_ops.OpError):
    """The worker answers this request. The caller never sees this error: ``Gate`` sends the reason instead."""

    fixed_terminal = True

    def __init__(self, reason: str) -> None:
        super().__init__("READ_DOOR_PASS", "the worker answers this request")
        self.reason = reason


def dispatch(command: Any, *injected: Any, **kwargs: Any) -> dict[str, Any]:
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
            long = attempt.shadow or attempt.rehearsal or _asks(command.name) is not None
            with _slot(Path(injected[0]), attempt, long=long) as (window, lease):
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


def serve_cell(attempt: read_door.Attempt, command: Any, root: Path, arguments: dict[str, Any],
               origin: Any) -> dict[str, Any]:
    """The worker holds its own lease for just this read. No control link or second sign-in.

    The worker's bulk work gives way and the vault's places are resolved once, as for a dispatched command: beside a
    busy thread, each file call gives up the interpreter lock and waits for it again."""
    from . import foreground_priority

    # What nobody waits for leaves one place to the callers.
    long = attempt.shadow
    if not _places.take(long=long, wait_s=read_door.COPY_MS / 1000 if attempt.confirms else 0):
        raise Pass("slots")
    try:
        if attempt.confirms:
            attempt.started = time.monotonic()  # Its time does not run while it waits for its place.
        with (nullcontext() if attempt.shadow else foreground_priority.request_foreground(),
              state_paths.resolution_scope()):
            return _serve_leased(attempt, command, root, arguments, origin)
    finally:
        _places.give_back(long=long)


def _serve_leased(attempt: read_door.Attempt, command: Any, root: Path, arguments: dict[str, Any],
                  origin: Any) -> dict[str, Any]:
    from . import writer_lease

    granted = writer_lease.get_manager().door_lease(1, wait_seconds=attempt.remaining_ms() / 1000)
    if granted is None:
        raise Pass("no_lease")
    try:
        granted.report(time.monotonic())
        with read_gate.window(root, read_gate.directory(), granted.lease) as window:
            if window is None:
                raise Pass("gate_closed")
            read_engine_client.open_store()
            return _serve(attempt, window, granted.lease, command, root, arguments, cell_origin=origin)
    finally:
        granted.end()


def hand_back(reason: str) -> None:
    """Give a read to the worker after all, when what the tool adds to the reply cannot be made here. Raises ``Pass``."""
    attempt = read_door.ATTEMPT.get()
    if attempt is not None:
        attempt.served, attempt.reason = False, reason
    raise Pass(reason)


def _asks(command: str) -> ModuleType | None:
    """The module that says what a search or a recall asks beyond what a page read does."""
    from . import read_door_recall, read_door_search

    return {read_door_search.COMMAND: read_door_search, read_door_recall.COMMAND: read_door_recall}.get(command)


def fault(error: BaseException) -> str:
    """What the status calls an error: the lease coordinator's by a name of their own, and any other ``error``."""
    if not isinstance(error, cli_ops.OpError) or error.code != "WRITER_COORDINATOR_UNAVAILABLE":
        return "error"
    refused = isinstance(error.__context__, urllib.error.HTTPError) and error.__context__.code in (401, 403)
    return "coordinator_refused" if refused else "coordinator_unavailable"


def _over_rest() -> bool:
    from . import capabilities

    surface = capabilities.current_active_surface()
    return surface is not None and surface.surface == "rest"


def _owners_read(attempt: read_door.Attempt, command: Any, arguments: dict[str, Any]) -> None:
    """Pass everything but a read that the owner asks of a command this door answers, in the way it answers it."""
    from . import commands, read_door_records, read_door_search
    from .governance import raw_protection
    from .governance.principal import effective_principal

    rest = _over_rest()
    attempt.command = name = read_door.name_of(command.name, rest=rest)
    modes = ("on", "shadow") if attempt.shadow or attempt.rehearsal else ("on",)
    if name not in read_door.commands_in(*modes) or not commands.invocation_is_read_only(command, arguments):
        raise Pass(read_door.NOT_A_READ)
    if rest and name not in read_door.REST_COMMANDS:
        raise Pass("surface")
    if not raw_protection.is_owner(effective_principal()):
        raise Pass("not_owner")
    attempt.owners = True
    if command.name == read_door_records.COMMAND:
        known = read_door_records.known_refusal(_given(command.name, arguments))
    elif name == read_door.SEARCH_REST and read_door_search.unported_over_rest(arguments):
        known = "search_rest_args_unported"
    else:
        known = None if (asks := _asks(command.name)) is None else asks.known_refusal(arguments)
    if known:
        raise Pass(known)


@contextmanager
def _slot(root: Path, attempt: read_door.Attempt, *, long: bool) -> Iterator[tuple[read_gate.Window, read_gate.Lease]]:
    """One of the door's reader places, with the read gate held shared until the block ends."""
    from . import foreground_signal
    from .collection_store import runtime
    from .read_door_process import DOOR

    with ExitStack() as held:
        if not _places.take(long=long, wait_s=read_door.COPY_MS / 1000 if attempt.confirms else 0):
            raise Pass("slots")
        held.callback(_places.give_back, long=long)
        if attempt.confirms:
            attempt.started = time.monotonic()  # Its time does not run while it waits for its place.
        lease = None if DOOR.link is None else DOOR.link.lease
        if lease is None:
            raise Pass("no_lease")
        runtime_dir = runtime_state.worker_directory()
        opened = time.monotonic()
        DOOR.window_opened(opened)
        try:
            # Nobody asked for a rehearsal, so the work that waits for a quiet service goes on.
            with (nullcontext() if attempt.rehearsal else foreground_signal.flight(root, runtime_dir),
                  read_gate.window(root, runtime_dir, lease) as window):
                if window is None:
                    raise Pass("gate_closed")
                # Inside the gate: whoever closes it to replace the store finds no reader of this read.
                with runtime.one_reads_pool(root):
                    yield window, lease
        finally:
            DOOR.window_closed(opened)


def _refuses_file(answer: read_engine_client.EngineReply) -> bool:
    """Whether the worker refuses to hand out the whole file of this reply (`egress._attach_raw_content`). It scans the
    file as it is stored, which the engine states apart where the reply shows the file's links by title."""
    from .governance import scrubber

    content = answer.reply.get("content")
    return isinstance(content, str) and scrubber.scrub_text(answer.records[0].get("fragment") or content)[1]


def _serve(attempt: read_door.Attempt, window: read_gate.Window, lease: read_gate.Lease, command: Any, root: Path,
           arguments: dict[str, Any], *, cell_origin: Any = None) -> dict[str, Any]:
    from . import (
        call_ledger,
        published_admission,
        read_door_recall,
        read_door_release,
        read_door_search,
        recall_summary,
        save_rebuild,
        source_corrections,
        speech_terms,
    )
    from .collection_store import ownership
    from .command_surface import mcp_request_id
    from .governance import companions, egress, receipts
    from .working_set_heat import _observed_client

    started = time.monotonic()
    if cell_origin is None:
        from .read_door_process import DOOR

        _forget(root)
    records, search, recall = (command.name == name for name in (
        "record_memory", read_door_search.COMMAND, read_door_recall.COMMAND))
    asks = _asks(command.name)
    observed = False
    if cell_origin is not None and not records:
        from . import pending_recall

        observed = pending_recall.custody_observed(root)
    held = _Held(
        window, lease, read_engine_client.boundary_digest(root), read_engine_client.governance_digest(root),
        source_corrections.receipts_stamp(root), cell_origin=cell_origin, observed_custody=observed)
    if search and arguments.get("people"):
        held = replace(held, faces=read_door_search.face_stamp(root))
    with ownership.read_scope(root) as owners:
        before = read_door_search.commits(root) if search or recall else None
        answer = _ask(attempt, held, command, root, arguments, started)
        if search and "error" in answer.reply:
            # The worker words, logs and times a refusal. One of a search names no page, so there is no release to decide.
            raise Pass("refused")
        vocabulary = answer.reply.get("vocabulary_delta") if recall else None
        if (records and cell_origin is None and DOOR.listing != "warmed"
                and any(egress._artifact_texts(answer.reply, False))):  # noqa: SLF001
            # The release step looks up the names in such text, and `_forget` has dropped the door's table of all files.
            # The worker keeps its own.
            raise Pass("names_unlisted")
        filtering = time.monotonic()
        # What the caller would see of a page that must not leave. A search names many pages, and shows some beside a hit.
        shown = read_door_search.logged_paths(answer) if search else None
        paths = [] if search or recall else list(dict.fromkeys(record["path"] for record in answer.records))
        with (
            egress.disclosure_boundary(root, command.name) as collector, published_admission.deciding(),
            companions.request_byte_proofs(),
            _store_view(root) if records and paths else _owned_pages(root),
        ):
            with published_admission.deciding(own=True), nullcontext() if records else _page_view(root):
                if search or recall:
                    try:
                        proof = read_door_release.read(
                            root, answer, before=before, due_rows=attempt.due_rows)
                        attempt.release_faults = proof.check(root, answer.reply, shown, search=search)
                    except egress.WorkingSetResolutionUnavailable:
                        raise Pass("names_unlisted") from None
                    if attempt.release_faults:
                        raise Pass("unrecorded")
                    if proof.beside and _withheld(attempt, root, sorted(proof.beside), whole=False):
                        # A link can name a page that must not leave, and the text does not say which page it means.
                        raise Pass("names_unlisted")
                    attempt.release_paths = frozenset(proof.paths)
                    paths = list(proof.paths)
                historical = {intent["path"] for intent in answer.intents if intent["kind"] == "correction_check"}
                citations = answer.reply.get("cited_by")
                warming = isinstance(citations, dict) and citations.get("state") == "warming"
                # A correction requires full release of each hop. A warming citation names the state of a collection
                # whose fields the worker would consider only at full release.
                in_full = asks is None and not records and (bool(historical) or warming)
                withheld = (_withheld(attempt, root, paths, whole=records or in_full) if asks is None
                            else asks.withheld(root, answer, arguments))
                # The worker shows a page that is released in part, so only the door would mark it as kept back.
                refused = _withheld(attempt, root, withheld, whole=False) if in_full and withheld else withheld
                replaced = [] if records or asks or withheld else _replaced(
                    attempt, root, answer.reply, [path for path in paths if path not in historical], held.corrections[1])
                if withheld or replaced:
                    # The mark of a page that the worker refuses for the same reason (`_withheld_page_refusal`), or that
                    # its search drops (`op_find`).
                    attempt.kept_back = {read_door.mark({"kind": read_door.WITHHELD, "path": path}): "withheld $.records[]"
                                         for path in refused or replaced}
                    raise Pass("withheld" if refused else "released_in_part" if withheld else "links_to_replaced")
                if asks is not None and save_rebuild.notice(root) is not None:
                    # Only Python's search and recall say that a rebuild is open. A records reply says it at its release.
                    raise Pass("saves_rebuilding")
                if recall:
                    read_door_recall.told_once(attempt, root, answer, arguments.get("session"))
                reply = read_door_search.packed(root, answer, shown or [], arguments, before) if search else answer.reply
                if not (records or recall):
                    # The engine holds no registry of the vault's speech terms, so Python adds them, as to its own reply.
                    reply = {**reply, **speech_terms.beside(root, reply)}
                if asks is None and not records:
                    # The first record is the page that was asked for. It bears the page's path when the page has no ref.
                    collector.refs = {page["path"]: page["unit"] for page in answer.records[:1]
                                      if page.get("unit", page["path"]) != page["path"]}
                # A header names its page by title and id alone. The filter decides and receipts a page by its path, which the
                # worker's reply still has when it is filtered. A unit names its page as its parent, and the filter reads that.
                unnamed = asks is None and not records and not {"path", "unit_ref"} & reply.keys() and bool(answer.records)
                shown_to_filter = {"path": answer.records[0]["path"], **reply} if unnamed else reply
                with egress.decided_slots(_decided(reply, paths)) if records else nullcontext():
                    result = egress.postfilter(command.name, shown_to_filter, root, request_kwargs=arguments)
                if unnamed and isinstance(result, dict):
                    result = {name: value for name, value in result.items() if name != "path"}
            coverage = _coverage(root, reply, arguments) if records else {}
            owners.finish()
            if attempt.shadow or attempt.sampled:
                attempt.kept_back = read_door.filtered(reply, result)
                attempt.lets_go = read_door_recall.let_go(answer) if recall else None
            if not isinstance(result, dict) or "error" in result:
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
            if result != reply and (reply.get("truncated") is True
                                    # nosemgrep: ep-lexical-intent -- a closed list of actions of the tool
                                    or arguments.get("action") == "find_title" or "content" in reply):
                # What follows a cut is counted from the rows as they were read, so the worker cuts its own. It also
                # releases the rows of a title by another rule than this filter's, and a masked file is no whole file.
                raise Pass("scrubbed")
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
    intents = [intent for intent in answer.intents if intent["kind"] != "correction_check"]
    if recall:
        if attempt.shadow or attempt.sampled:
            attempt.cut_short = recall_summary.cut_short(answer.reply)
        claims = [intent for intent in intents if intent["kind"] == "claim"]
        if claims:
            claims.append({"kind": "vocabulary_proposal", "block": vocabulary})
        intents = [intent for intent in intents if intent["kind"] == "query_log"]
        if not attempt.shadow:
            receipts_left = [intent for intent in attempt.intents if intent["kind"] == "receipt"]
            attempt.noted = [*receipts_left, *intents, *claims] if attempt.sampled else None
            read_door_recall.leave(attempt, root, arguments, result)
            intents = []
        else:
            intents += claims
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


def _reply_bytes(result: dict[str, Any]) -> int:
    """How long the MCP reply around ``result`` is, but for a notice: it carries the result, and the result's text."""
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)
    return len(text.encode()) + len(json.dumps(text, ensure_ascii=False).encode())


def _withheld(attempt: read_door.Attempt, root: Path, paths: list[str], *, whole: bool) -> list[str]:
    """The pages and collections that a reply came from and that may not leave now. Records leave ``whole`` or not at
    all: the engine never shortens one. Many pages can link one, so they are decided together, while there is time."""
    from .governance import egress

    released: set[str] = set()
    for start in range(0, len(paths), RELEASE_PAGES):
        if start:
            _in_time(attempt)
        released |= egress.release_among(
            root, paths[start:start + RELEASE_PAGES], level=egress.LEVEL_FULL if whole else egress.RELEASE_FLOOR)
    return [path for path in paths if path not in released]


def _in_time(attempt: read_door.Attempt) -> None:
    if attempt.remaining_ms() <= 0:
        raise Pass("budget")


def _replaced(
    attempt: read_door.Attempt, root: Path, reply: dict[str, Any], paths: list[str], ids: frozenset[str],
) -> list[str]:
    """The Sources that a correction replaced among the pages that a page links. The engine shows their titles, and
    Python leaves such a link as it is stored. Each page's own id decides, so this process needs no index for it.
    ``ids`` name what was replaced when the read began, and the release check finds one that was replaced since."""
    from . import source_corrections

    if not ids:
        return []
    silence = source_corrections.Silence(ids, unplaced=ids, root=root)
    replaced = []
    for path in paths:
        if path == reply.get("path"):
            continue
        _in_time(attempt)
        if silence.covers(path):
            replaced.append(path)
    return replaced


def _decided(reply: dict[str, Any], paths: list[str]) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """The members in which a records reply names the collections and the sources that it came from. ``_withheld``
    decided these paths, so the filter leaves these members alone, as it does in the worker for a collection that the
    store owns. The engine serves no other."""
    for member, name in (("source_versions", "path"), ("collections", "manifest_path")):
        for index, row in enumerate(reply.get(member) or ()):
            if row.get(name) in paths:
                yield (member, index, name), row[name]


@state_paths.outside_resolution_scope()  # It decides by the host's configuration as it is now.
def _recheck(attempt: read_door.Attempt, held: _Held, root: Path) -> None:
    """The release check (D10): the store, the writer, the connector configuration, the governance and the replaced
    Sources are still the ones that the reply was read under, and nothing is withheld from the caller."""
    from . import read_door_search, source_corrections
    from .governance import policy, raw_protection
    from .governance.principal import effective_principal

    if held.cell_origin is not None:
        from . import cloud_origin, writer_lease
        from .governance.principal import cloud_owner_binding_matches

        if (cloud_origin.current() is not held.cell_origin
                or not cloud_owner_binding_matches(held.cell_origin.origin.cell_id)
                or not cloud_origin.matches(effective_principal())):
            raise Pass("login_changed")
        if attempt.command == "read_memory":
            from . import pending_recall

            if pending_recall.custody_observed(root) != held.observed_custody:
                raise Pass("custody_changed")
        current = held.lease if writer_lease.get_manager().cell_lease_current(held.lease) else None
    else:
        from .read_door_process import DOOR

        # A renewal for another writer is not this window's.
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
    if held.faces is not None and read_door_search.face_stamp(root) != held.faces:
        raise Pass("people_moved")
    _in_time(attempt)


def _coverage(root: Path, reply: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
    """What leads a query reply on a connected collection, as ``source_refresh.with_coverage`` words it. A read's first
    page says how complete the collection is."""
    from . import source_refresh, source_schedule

    # nosemgrep: ep-word-membership -- the one action whose reply carries coverage
    connected = source_refresh.connected_source(root, reply) if arguments.get("action") == "query" else None
    if connected is None:
        return {}
    if arguments.get("continuation"):
        return {"coverage": source_refresh.ON_FIRST_PAGE}
    row, collection_id = connected
    if source_schedule.is_moving(root, row.key):
        raise Pass("coverage_moves")

    def known(read: Callable[[], Any]) -> Any:
        try:
            return read()
        except Exception:  # noqa: BLE001 - the worker may have what the door could not read, and shows `unknown` if not
            raise Pass("coverage_unread") from None

    return {"coverage": source_refresh.of_first_page(root, row, collection_id, known)}


def kept_ms(command: str | None) -> int:
    """What the door keeps of a caller's budget from the engine."""
    return sum(_PARTS_MS.get(command or "", (RELEASE_MS, read_door.ENGINE_LATE_MS)))


def _ask(attempt: read_door.Attempt, held: _Held, command: Any, root: Path, arguments: dict[str, Any],
         started: float) -> read_engine_client.EngineReply:
    """The engine's answer to one read of the owner's, or ``Pass``."""
    from . import deferred_index, read_door_recall, read_door_search, read_engine_recall_day
    from .collection_store import connection
    from .governance.principal import effective_principal

    engine = read_engine_client.client()
    if engine is None:
        raise Pass("engine_off")
    more: list[str] = []
    operation, _ = _OPERATIONS[command.name]
    # The hook's arguments over REST have no defaults to leave out.
    search_rest = attempt.command == read_door.SEARCH_REST
    given = dict(arguments) if search_rest else _given(command.name, arguments)
    release_ms, late_ms = _PARTS_MS.get(attempt.command or "", (RELEASE_MS, engine.hard_bound_ms))
    reserved_ms = release_ms + late_ms
    digests = {"connector_boundary": held.boundary, "governance": held.governance}
    answers = None
    if command.name != "record_memory":
        if search_rest:
            # REST has already coerced the grouped arguments. MCP spelling can drop an explicit mode.
            args = given
            state = {"read": read_engine_client.read_frame_state(root, surface_kind="rest")}
        else:
            if command.name == read_door_search.COMMAND:
                given.pop("deep", None)  # the engine finds the hits, and `packed` adds their pack
            args, state = _page_frame(command, root, given)
        if held.observed_custody:
            # The worker may have observed custody before the HTTP lifespan opened the shared file.
            # The engine treats a missing proof as unsafe at generation zero.
            state["read"]["store"]["custody_mark"] = None
        if _asks(command.name) is not None:
            # A recall searches too.
            state["search"], more = read_door_search.frame_state(root)
        if command.name == read_door_search.COMMAND and args.get("people"):
            state["people"], files = read_door_search.face_frame(root, args["people"])
            more.extend(files)
        if command.name == read_door_recall.COMMAND:
            # The engine takes no recall without its turn, and the empty one of a hook's session fetch is a default.
            args.setdefault("turn", "")
            args = read_door_recall.for_engine(args)
            state["recall"], files = read_door_recall.frame_state(root, args)
            if args.get("conversation") is not None:
                # The engine reads it in the state, within its bounds and without credentials, and here only that it came.
                args = {**args, "conversation": True}
            more, answers = [*more, *files], read_engine_recall_day.answers(root, args.get("purpose"))
    else:
        waits_until = time.monotonic() + (attempt.remaining_ms() - reserved_ms - ENGINE_MS) / 1000
        args, state = _records_frame(root, given, waits_until, in_worker=held.cell_origin is not None)
        titles = state["records"]["titles"]
        more = [titles["names"]["file"]] if titles and titles["names"] else []
    store = connection.store_path(root)
    files = {path.relative_to(store.parent).as_posix(): read_engine_client.file_identity(path)
             for path in (store, deferred_index.store_path(root), *(store.parent / name for name in more))
             if path.exists()}
    who = read_engine_client.principal_frame(root, effective_principal())
    if held.cell_origin is not None and not who["unrestricted"]:
        raise Pass("restricted")
    asked = time.monotonic()
    attempt.timings["frame"] = (asked - started) * 1000  # of a read that comes too late as well
    budget = attempt.remaining_ms() - reserved_ms
    if budget <= 0:
        raise Pass("budget")
    answer = engine.request(
        operation, args, principal=who,
        # The engine reads until its reply grace before this budget. The door itself waits only as long as it says.
        budget_ms=int(budget) + read_engine_client.REPLY_GRACE_MS, wait_ms=int(budget) + late_ms,
        guard_reserve_ms=0,
        store={
            "root": str(store.parent), "store_id": held.window.store_id, "instance_id": held.window.instance_id,
            "gate": read_gate.frame_paths(root, read_gate.directory()), "files": files,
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


def _given(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """The arguments of a command that say more than its defaults: what the engine is asked with."""
    defaults = _defaults(name)
    return {name: value for name, value in arguments.items() if name not in defaults or value != defaults[name]}


def _page_frame(command: Any, root: Path, given: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The arguments and the state that the engine reads a page by."""
    from . import capabilities, public_surface, read_door_page_parts, read_engine_unit_state

    try:
        tool, public = public_surface.public_surface().spell(command.name, given)
    except ValueError:
        tool, public = None, {}
    if tool != _tool(command.name):
        raise Pass("args_unported")
    surface = capabilities.current_active_surface()
    return public, {
        "read": read_engine_client.read_frame_state(
            root, surface_kind="mcp" if surface is None else surface.surface,
            units=read_engine_unit_state.wanted(public), args=public,
        ),
        **read_door_page_parts.frame(root, public),
    }


def _records_frame(root: Path, given: dict[str, Any], waits_until: float, *,
                   in_worker: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """The arguments and the state that the engine reads records by. ``waits_until`` ends every wait, and Python then
    answers: the engine gives a whole answer or none."""
    from . import foreground_priority
    from .collection_store import runtime
    from .command_surface import serves_no_rendered

    owed = runtime.owed_in_worker if in_worker else runtime.owed_to_request
    while saves := owed(root, given.get("collection")):
        if time.monotonic() >= waits_until:
            raise Pass("saves_pending")
        # The store thread's saves may need bulk work, which would otherwise wait for this very read.
        with foreground_priority.awaiting_bulk():
            time.sleep(SAVES_LOOK_SECONDS)
    if saves is None:
        raise Pass("saves_unknown")
    return given, {"records": read_engine_client.records_frame_state(
        root, given, flat=serves_no_rendered(), pending_saves=saves)}


@contextmanager
def _store_view(root: Path) -> Iterator[None]:
    """Bind the store's last commit for this process's own reads, as the worker binds it beside its store thread.

    Python reads the store to decide the release of a collection that the store owns."""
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
    """Decide the pages of collections that a reply names. No store server runs in this process, and without one each
    page that the store owns counts as withheld. The store is opened at the first of them."""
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


def _forget(root: Path) -> None:
    """Drop every governance input an earlier request left in this process. The worker's own writes clear these in
    the worker; nothing tells the door, so it asks again for each request. Two lists stay: the names of the vault's
    files, which each use checks, and the private files as they were when the door started (design D10)."""
    from .governance import (
        admission_memo,
        connector_boundary,
        egress,
        membership,
        page_admission,
        policy,
    )
    from .read_door_process import DOOR

    policy.forget(root)
    membership.clear_memo()
    page_admission.forget_scopes(root)
    admission_memo.forget(root)
    if DOOR.listing == "warmed":
        egress.forget_decisions()
    else:  # Nobody has proved that the times of every folder can be trusted here, so the vault is listed for each read.
        egress.clear_decision_memo()
    connector_boundary.forget()


# -- warming ----------------------------------------------------------------------------------------------------


def prime() -> str | None:
    """Rehearse the flow for each command, on a name nothing holds. Raises ``Pass`` while something that
    every request needs is not there: the lease, the gate or the engine. Gives what became of the engine's folder
    listing (``_list_folders``), or None without a command that needs one."""
    from . import reserved_paths, vault

    warmed = read_door.commands_in("on", "shadow")
    for name in warmed:
        attempt, passed = _rehearse(name, _OPERATIONS[read_door.command_of(name)][1])
        # Any other answer of the engine's stands until the vault or the release changes, so it is no reason to wait.
        if "engine" not in attempt.timings or passed.reason == "store_closed":
            raise passed
    if warmed:
        # The first release walks the vault for its private files, which takes longer than a caller waits.
        reserved_paths.warm_identity_catalogue_before_boundary(vault.resolve_vault())
    if "read_memory" not in warmed:
        return None
    return _list_folders(lambda: _rehearse("read_memory", _NO_PAGE)[1].reason)


def rehearse_again() -> None:
    """Rehearse each command once more. A machine that is short of memory puts away what a door that nobody asks holds,
    and the next read would then wait for it. An engine that keeps no list of every folder yet goes on with that, because
    until then the door lists the vault for each read. It gets one read for it, since a caller waits while it lists."""
    from .read_door_process import DOOR

    warmed = read_door.commands_in("on", "shadow")
    for name in warmed:
        _rehearse(name, _OPERATIONS[read_door.command_of(name)][1])
    if "read_memory" in warmed and DOOR.listing != "warmed":
        DOOR.listing = _list_folders(lambda: _rehearse("read_memory", _NO_PAGE)[1].reason, reads=1)


def _rehearse(name: str, arguments: dict[str, Any]) -> tuple[read_door.Attempt, Pass]:
    """Run one read that names nothing through the engine, for nobody."""
    from . import capabilities, commands, server_rest, vault
    from .governance import principal

    command = next(command for command in commands.product_commands_for("mcp") if command.name == read_door.command_of(name))
    rest = name in read_door.REST_COMMANDS
    surface = server_rest.surface() if rest else None
    if surface is not None and command.name == "activate_context":
        # Most recalls over REST are the hooks', and the engine keeps what it built for their spelling.
        surface = capabilities.for_agent(surface)
    attempt = read_door.Attempt(rehearsal=True)
    token = read_door.ATTEMPT.set(attempt)
    try:
        with (principal.request_scope(principal.owner_principal(surface="rest" if rest else "mcp")),
              capabilities.active_surface(surface) if surface is not None else nullcontext()):
            dispatch(command, vault.resolve_vault(), **arguments)
    except Pass as passed:
        return attempt, passed
    finally:
        read_door.ATTEMPT.reset(token)
    raise AssertionError("a rehearsal ends as a pass")


def _list_folders(read: Callable[[], str], *, reads: int = LISTING_READS) -> str | None:
    """Have the engine list the vault's folders, so that no caller waits for it. ``warmed`` once it keeps them all, else
    what the engine says of its listing: ``unfinished`` where the reads ran out first, or where a folder ends each walk.
    An engine that keeps none walks for each read, so it gets one at most. None when it could not be asked."""
    try:
        engine = read_engine_client.client()
        for _ in range(reads):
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
    """The public tools and REST paths that the engine serves. Commands held over from a release run in shadow."""
    commands = [command for command in read_door.commands_in("on") if command not in held_over]
    return read_door.Routes(
        {_tool(command): command for command in commands if command not in read_door.REST_COMMANDS},
        _rest_paths(commands))


def _rest_paths(names: Collection[str]) -> dict[str, str]:
    paths = {}
    if read_door.RECALL_REST in names:
        paths.update({f"/api/{name}": read_door.RECALL_REST for name in (read_door.RECALL, _tool(read_door.RECALL))})
    if read_door.RECORDS_REST in names:
        paths[f"/api/{read_door.RECORDS}"] = read_door.RECORDS_REST
    if read_door.SEARCH_REST in names:
        paths[f"/api/{_tool(read_door.SEARCH)}"] = read_door.SEARCH_REST
    return paths


def shadowed(held_over: Collection[str] = (), stopped: Collection[str] = ()) -> read_door.Routes:
    """The requests this door wants copies of, including REST paths counted as surface hand-backs. The owner stopped the
    comparison of the ``stopped`` commands."""
    names = [*(command for command in read_door.commands_in("shadow") if command not in stopped), *held_over]
    commands = [command for command in names if command not in read_door.REST_COMMANDS]
    paths = {f"/api/{name}": command for command in commands if command not in (read_door.RECALL, read_door.RECORDS)
             for name in ((command,) if command == read_door.SEARCH else (command, _tool(command)))}
    return read_door.Routes({_tool(command): command for command in commands}, paths | _rest_paths(names))


def unserved_surface(name: str, arguments: dict[str, Any]) -> str:
    """Why the engine does not answer a REST request: the surface, or because it asks for no read at all."""
    from . import commands

    command = next(command for command in commands.product_commands_for("mcp")
                   if command.name == read_door.command_of(name))
    return "surface" if commands.invocation_is_read_only(command, arguments) else read_door.NOT_A_READ
