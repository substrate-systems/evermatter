"""What this process owes the save core, a second process that commits to its vault's collection store.

A worker that serves a core registers it here (`serve`), and an exclusive window closes it (`window`):
a store replacement, an export, a create and a storage cutover each need the store file to themselves.
An install without a core registers nothing, and pays one dictionary look per window.
"""

from __future__ import annotations

import copy
import logging
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Protocol

from .collection_store import connection

if TYPE_CHECKING:
    from .save_protocol import SaveReply
    from .save_settle import Settled
    from .semantic_contract import SemanticCorpusContext

logger = logging.getLogger(__name__)


class CoreSilent(Exception):
    """The core did not acknowledge ``close`` within its bound."""


class Core(Protocol):
    """The control side of one core process, as the door drives it."""

    def close(self) -> None:
        """End the core's lease, and return once it says that it holds no connection to the store.

        Raises `CoreSilent` when that does not come in time.
        """

    def kill(self) -> None:
        """Kill the core, and return only once its process has exited."""


#: How long the reply to a save waits for all its advice on names that no page answers to, in seconds of wall time: whether
#: one deserves a page, and those in its reminder. A name that is not ready by then waits for the audit.
NAMES_SECONDS = 0.2

_LOCK = threading.Lock()
_CORES: dict[Path, Core] = {}
#: How many windows hold each root's store now: an export inside a create is one window to the core.
_WINDOWS: dict[Path, int] = {}


def serve(vault_root, core: Core) -> None:
    """Let ``core`` commit to this vault's store from here on. Call it before the core gets its lease.

    Raises `CollectionStoreError` while an exclusive window holds the store, while this process does not follow
    the store's commits, whose caches could then release a page that the core withheld, and when this process's
    SQLite can damage a store that a second process also writes. The door serves the save through Python then.
    """
    from .vault_store import foreign_commits

    connection.check_second_writer_sqlite()
    root = Path(vault_root).resolve()
    with _LOCK:
        if root in _WINDOWS:
            raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "an exclusive window holds the collection store")
        if not foreign_commits.active(root):
            raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "this process does not follow the collection store")
        if _CORES.setdefault(root, core) is not core:
            raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "another save core already serves this collection store")


def withdraw(vault_root, core: Core) -> None:
    """Forget ``core``, whose lease or process ended."""
    root = Path(vault_root).resolve()
    with _LOCK:
        if _CORES.get(root) is core:
            del _CORES[root]


def serving(vault_root) -> bool:
    """Whether a core may commit to this vault's store now."""
    return bool(_CORES) and Path(vault_root).resolve() in _CORES


def turn_wanted(vault_root) -> bool:
    """Whether this vault's core waits for the mutation boundary, or for the store's write lock behind it.

    The core raises the boundary's waiters lock while it waits for either one, as a Python writer does for the
    boundary. It gives up after a quarter of a second, and cannot end a transaction of this process, so work
    that holds one looks here between two of its units and rolls back.
    """
    if not serving(vault_root):
        return False
    from . import writer_lease

    return writer_lease.active_manager()._mutation_coordinator_for(Path(vault_root)).another_process_waits()


def kill(vault_root) -> bool:
    """Kill this vault's core, which stalled, and return once its process exited. False when none serves."""
    root = Path(vault_root).resolve()
    core = _CORES.get(root)
    if core is None:
        return False
    logger.warning("the save core kept the store past its bound, so it is killed")
    _kill(core)
    withdraw(root, core)
    return True


@dataclass
class _Advice:
    """The advice about a save of the core (`write_advice.Advice`): the reminder that Python gives with the first save
    after a pause, and of a page the names that it newly links and that no page answers to, and whether a collection
    that it belongs to should have a row of it. The reply says that the rest is missing.

    What the advice stores is no advice. A page that the save created has its question whose it is opened here too.
    """

    vault_root: Path
    ref: str | None
    #: The page, or nothing for a row.
    path: str = ""
    created: Sequence[str] = ()
    #: What the page linked before the save, or None when the save links no new name of that kind.
    named_before: Sequence[str] | None = None
    #: What the core says of the collection that the page belongs to.
    route: Mapping[str, Any] | None = None
    #: Whether the page is new, or an edit of one that was there.
    is_new: bool = False
    owes_due: bool = False
    #: The pause that this save ended, as `capture_sweep.note_write` tells it.
    _pause: Any = None

    def before(self) -> None:
        from . import capture_sweep

        self._pause = capture_sweep.note_write(self.vault_root, ref=self.ref)
        for path in self.created:
            _ask_whose(self.vault_root, path)

    def inside(self) -> dict[str, Any]:
        from . import (
            call_spans,
            capture_sweep,
            find_corpus,
            request_budget,
            semantic_writes,
            write_advice,
        )

        blocks: dict[str, Any] = {write_advice.SKIPPED_KEY: True}
        # A page that holds only a part of what the collection declares gets the route alone (`records_disposition`).
        is_whole = bool((self.route or {}).get("matched_predicates"))
        if self._pause is None and self.named_before is None and not is_whole:
            return blocks
        corpus = _corpus_at_hand(self.vault_root) if self.path else None
        state = None if corpus is None else corpus.pages.get(self.path)
        limit = request_budget.RequestBudget(seconds=NAMES_SECONDS)
        if state is not None and self.named_before is not None:
            # Of the page before the save the advice reads its links alone.
            before = SimpleNamespace(body_wikilinks=[(name, 0) for name in self.named_before])
            with capture_sweep.names_within(limit):
                candidate = blocks["entity_candidate"] = semantic_writes._entity_candidate_block(
                    self.vault_root, state, corpus, previous_state=before)
                if not write_advice.out_of_time():
                    blocks["undeclared_referents"] = semantic_writes._undeclared_referents_block(
                        self.vault_root, state, corpus, previous_state=before, candidate=candidate)
        if self._pause is not None:  # last, because the names above share their index of the Entities with it
            page: Any = state
            if page is None and self.path:
                # Without a corpus the reminder lists no name without a page, but the page's domains still decide on it.
                page = find_corpus.parse_page(self.vault_root / self.path, 0, self.vault_root)
            with call_spans.span("post_commit.capture_sweep"):
                blocks["capture_sweep"] = capture_sweep.advisory(
                    self.vault_root, self._pause, page_state=page, corpus=corpus, names_limit=limit)
        if is_whole:  # last, because it can record a question as asked, which a fault in a later step would lose
            blocks["records_routing"] = write_advice._guarded("records routing", self._filing)
        return blocks

    def _filing(self) -> dict[str, Any] | None:
        """The route with the question whether to file the page, or with the row to file it as."""
        from . import semantic_contract, semantic_writes, vault

        # The generation at hand may be from before the save, so the page is read again.
        source, _guard = vault.read_guarded_text(self.vault_root, self.vault_root / self.path)
        state = semantic_contract.build_page_state(self.vault_root, self.path, source)
        return semantic_writes._records_routing_for_delivery(
            self.vault_root, self.route, state=state, created=self.is_new)

    def due(self) -> dict[str, Any]:
        return {}


def _ask_whose(root: Path, path: str) -> None:
    """Open the ownership question of a page that the core created, as `ownership_review.suggestion_after_write` does
    of one that Python created. The ledger is the only record that the question exists."""
    from . import find_corpus, note_types, ownership_review

    if (page := find_corpus.parse_page(root / path, 0, root)) is None:
        return
    subject = ownership_review.subject_of(
        root, path, page_type=page.page_type, frontmatter=page.frontmatter, title=page.title,
        type_basis=note_types.Basis(root))
    if subject is not None:
        ownership_review.mark_page_asked(root, path, page.frontmatter)


def _corpus_at_hand(root: Path) -> SemanticCorpusContext | None:
    """The generation that this process keeps, which followed the save, or None: a reply waits for no build of the vault,
    and its names then wait for the audit."""
    from . import semantic_contract

    published = semantic_contract.borrow_published_corpus(root)
    return None if published is None else published.corpus


def _page_of(terminal: Mapping[str, Any]) -> str:
    """The page that a save of notes is about: of two, the one that takes the other's place."""
    return terminal["path"] if "path" in terminal else terminal["leaf_result"]["new_path"]


def _advised(root: Path, terminal: Mapping[str, Any], said: Mapping[str, Any]) -> dict[str, Any]:
    """The answer of a page's save, with the place that the request's worker puts the advice in."""
    leaf = terminal["leaf_result"]
    if "edit" in leaf:  # an accepted relation answers around the edit that it made
        return {**leaf, "edit": _advised(root, {**terminal, "leaf_result": leaf["edit"]}, said)}
    holder = next((name for name in ("creation", "semantic") if name in leaf), None)
    slot = _defer(root, _Advice(
        root, said.get("page_ref"), _page_of(terminal), said.get("created", ()), said.get("named_before"),
        route=leaf[holder].get("records_routing") if holder else None, is_new=holder == "creation"))
    return {**leaf, holder: {**leaf[holder], **slot}} if slot and holder else leaf


def _defer(root: Path, advice: _Advice) -> dict[str, str]:
    """Leave ``advice`` to the request's worker, and return what marks its place in the answer. Without a worker only
    what it stores is done, here."""
    from . import write_advice

    if (collector := write_advice.current(root)) is None:
        write_advice._guarded("advice before", advice.before)
        return {}
    return {write_advice.SLOT_KEY: collector.defer(advice)}


def _follow_row(root: Path, leaf: dict[str, Any], collection: str, *, is_advised: bool) -> dict[str, Any]:
    """Follow a saved row of ``collection``, its manifest's path, and return its answer. Python logs a record under that
    path, and no plan."""
    from . import query_log, structured_collections
    from .collection_store import runtime

    if plan := leaf.get("plan_id"):
        ref = structured_collections.plan_ref(leaf["collection_id"], plan)
    else:
        ref = structured_collections.record_ref(leaf["collection_id"], leaf["item_key"])
        query_log.log_write_call(tool="record_memory", written_path=collection, cited_sources=[])
    runtime.wake_store_thread(root)  # its due-state step is due now, and no page of the commit asks for the thread
    return {**leaf, **_defer(root, _Advice(root, ref))} if is_advised else leaf


def follow_saved(vault_root, reply: SaveReply) -> dict[str, Any]:
    """Do for a save that the core committed what this process does after a commit of its own, and return its terminal.

    The door saves through `LeaseManager.invoke`, with the core where the command's leaf would run, and calls this
    there, before the terminal is persisted: the late steps wait for that, as they always do. What stands around a
    save of Python's, such as the claim, the vocabulary's delivery and the additions to its reply, so stands around
    the core's too, and is not repeated here. The caches and queues that follow the store itself follow the commit
    without it (`vault_store.foreign_commits`).
    """
    from . import save_check, save_protocol, writer_lease

    writer_lease.mark_active_mutation_committed()
    save_check.wake()  # a thread of its own checks the save. Nothing here waits for it
    try:
        return _follow(vault_root, reply)
    except save_protocol.FAILED as error:
        # A missing answer still needs settlement. A failed side effect cannot undo a known commit.
        if reply.terminal is None or "leaf_result" not in reply.terminal:
            raise
        logger.warning("Could not follow a committed save (%s). Returning its stored answer.", type(error).__name__)
        return reply.terminal


def _follow(vault_root: Path, reply: SaveReply) -> dict[str, Any]:
    from . import episode_memory, promotions, query_log, working_set_heat, writer_lease
    from .vault_store import batch

    root = Path(vault_root).resolve()
    said: dict[str, Any] = {name: value for intent in reply.intents for name, value in intent.items()}
    terminal, wrote = dict(reply.terminal or {}), said["wrote"]
    if (read := said.get("read")) is not None:
        # Python opens the page that it puts back to an earlier text, as a reader does.
        query_log.log_get_call(read_path=read)
        working_set_heat.note_selection(root, [read], "read")
    moved_to = [new for _old, new in said.get("moved", ()) if new in wrote]
    # Of a move the person worked on its page. The pages whose links follow it are written by no person.
    with working_set_heat.primary_paths(moved_to) if moved_to else nullcontext():
        heat = working_set_heat.observe_commit(working_set_heat.begin_commit(root, [root / path for path in wrote]))
    working_set_heat.persist_commit(heat)
    for kept in said.get("promoted", ()):
        promotions.record(root, kept["kind"], kept["subjects"])
    if (recorded := said.get("episode_recorded")) is not None:
        terminal = episode_memory.follow_recorded(root, terminal, recorded)
    elif "collection_made" in said:
        from . import save_follow_create

        terminal = save_follow_create.follow(root, terminal, said["row_saved"], said["collection_made"])
    elif (collection := said.get("row_saved")) is not None:
        terminal["leaf_result"] = _follow_row(
            root, terminal["leaf_result"], collection, is_advised="advice_skipped" in said)
    elif (registry := said.get("registry_saved")) is not None:
        _follow_registry(root, registry)
    elif "binned" in said or "unbinned" in said:
        # Python gives no advice about a page that left the vault's knowledge or came back to it, and logs neither.
        _follow_bin(root, terminal["leaf_result"], said)
    elif moved_to:
        pass  # Python neither logs a move as a write nor gives advice with it
    elif terminal.get("leaf_result", {}).get("operation") == "manage_packs":
        pass  # an exported pack is a file beside the store: no page to advise on, and Python logs no write for it
    elif (trace := writer_lease.active_mutation_trace()) is not None:
        # Python logs a new page and an observation as a write, and an edit of a page's text or fields not.
        logged = said.get("logged") or ({"tool": trace[1], "cited_sources": []} if trace[1] == "observe_memory" else None)
        if logged is not None:
            query_log.log_write_call(written_path=_page_of(terminal), **logged)
            working_set_heat.note_citations(root, logged["cited_sources"])
        # Only a save that says which advice it went without has a place for it: evidence has none in its answer.
        if "advice_skipped" in said:
            terminal["leaf_result"] = _advised(root, terminal, said)
    if wrote:
        # The rows of the pages are in the commit, and the report says so of each path that has them.
        writer_lease.defer_until_terminal_persisted(lambda: batch._derived_report(root, wrote))
    return terminal


def _follow_bin(root: Path, leaf: Mapping[str, Any], said: Mapping[str, Any]) -> None:
    """What `delete_file` does after its commit: judge the Sources that the page cited again, which only its text names.

    What a recovery owes follows the store's commit, as for every page (`collection_store.runtime`)."""
    from . import due_state, note_types, source_closure
    from .vault_store import read

    if (rel := said.get("binned")) is None:
        return
    if (body := read.owned_bytes(root, leaf["trash_path"])) is None:
        return  # somebody took the page out again
    prior = body.decode("utf-8")
    # The store thread's own item is all that a page needs which cited nothing, and that item counts the save.
    if source_closure.source_claims(prior, note_types.Basis(root)):
        due_state.refresh_after_writes(root, [due_state.PageWrite(rel, prior_markdown=prior)], governed=())


def _follow_registry(root: Path, saved: Mapping[str, Any]) -> None:
    """What `registry.commit` does after its own commit: the new keys are recorded as promotions, and the oldest kept
    versions go, in a commit of their own. Both are best effort. The caches of the registry follow the commit itself.

    The save took the vault's boundary in the core, so this process takes it here, on the thread that commits. The registry
    of projects keeps no versions, and no key of it is a promotion."""
    if "version" not in saved:
        return
    from . import promotions, registry_history, writer_lease
    from .collection_store import preview, runtime
    from .vocabulary import registry_spec

    def work() -> None:
        spec = registry_spec(saved["name"])
        # First: a boundary that stays busy ends this work. A later save removes the old versions, and none records these keys.
        promotions.record_registry(root, spec, tuple(saved["added"]), saved["rendered"], version=saved["version"])
        with writer_lease.active_manager().mutation_guard(root, operation="schema_memory"):
            registry_history._prune(root, spec.stem)  # noqa: SLF001

    try:
        if preview.bound_writer(root) is not None:
            work()
        elif (server := runtime._server(root)) is not None:  # noqa: SLF001
            server.call(work)
    except Exception:  # noqa: BLE001 - the save stands, and a later save prunes again
        logger.debug("the work after a registry's save was not done", exc_info=True)


def follow_settled(
    vault_root, command: str, settled: Settled, *, arguments: Mapping[str, Any] | None,
    login: Mapping[str, Any] | None = None, part: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Follow a save of the core whose own call died, or did not learn of the commit, and return its terminal.

    The call or the sweep that ends the save's claim does this, once. Nobody waits for the advice on the page any more,
    so only what the advice stores is done. A sweep has no caller, and gives the save's as ``login``, the stored record
    of its principal. ``arguments`` are those of the call, or None where nobody can say them: only what the commit itself
    asks for is done then. ``part`` is of `save_route.follow_settled`.

    A call that died after its own work here and before its terminal was stored is followed twice, which leaves one line
    too many in a log. A process that dies after it ended the claim and before this ran leaves the save without it: the
    save and its answer stay. The line in the log, the heat, what the answer says of the page and the names of a file's
    tables are lost, the bytes of the upload go with the next clean-up, and the sweeps of the media find the file.
    """
    from . import save_protocol, save_route, write_advice, write_intake, writer_lease
    from .governance.principal import request_scope

    terminal = copy.deepcopy(settled.result or {})  # the steps write into it, and the caller compares it with the stored one
    reply = save_protocol.SaveReply(save_protocol.SAVED, None, terminal=terminal, intents=settled.intents)

    def work() -> dict[str, Any]:
        with nullcontext() if login is None else request_scope(write_intake.restore_principal(login)), \
                write_advice.suspended():
            followed = follow_saved(vault_root, reply)
            if arguments is not None and (named := write_intake.command_named(command)) is not None:
                save_route.follow_settled(Path(vault_root).resolve(), named, arguments, followed, part)
            return followed

    return writer_lease.run_after_terminal((str(terminal.get("request_id") or ""), command, "none"), work)


@contextmanager
def window(vault_root) -> Iterator[None]:
    """Hold the store against the core for the body.

    The body starts only once the core said that it closed its connections, or once its process exited. It never
    starts on a spent bound, as a read door's transition may: a core that still commits would write to a store
    that the window replaces. A core that can be neither closed nor killed refuses the window instead.
    """
    root = Path(vault_root).resolve()
    with _LOCK:
        _WINDOWS[root] = _WINDOWS.get(root, 0) + 1
        core = _CORES.get(root)
    try:
        if core is not None:
            _close(core)
            withdraw(root, core)
        yield
    finally:
        with _LOCK:
            _WINDOWS[root] -= 1
            if not _WINDOWS[root]:
                del _WINDOWS[root]


def _close(core: Core) -> None:
    try:
        core.close()
        return
    except CoreSilent:
        logger.warning("the save core did not close its connections in time, so it is killed")
    _kill(core)


def _kill(core: Core) -> None:
    try:
        core.kill()
    except Exception as error:
        raise connection.CollectionStoreError("COLLECTION_STORE_BUSY", "the save core could not be stopped") from error
