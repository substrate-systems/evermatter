"""Both programs answer some of a Cloud cell's reads, and no caller waits for that (design D19).

While a command is in ``shadow``, Python answers its caller. Once that reply has left, the engine answers the same request
on one thread of its own, with the login that the worker verified. A command whose setting says ``on`` runs in the shadow
too, until this cell's own comparisons in the running release allow it (``forbids_on``). Then the engine answers, and about
some of the replies that it served Python is asked afterwards. What a pair means is not decided here: ``read_door_verdict``
and ``read_door_shadow`` judge it, as they do for the door of a personal service. A second read that confirms a wrong reply
leaves the command to Python for the rest of this release, and the next worker reads that before its engine answers anybody.

One pair is compared at a time, and only while no other request runs. A read that comes meanwhile is counted, no more.

What is kept stays in the cell's own state folder and in no backup of it: a digest of the request, never its words, and
where two replies differ, never what they say. A row goes after ``KEPT_DAYS``, and every row goes once nothing is compared
any more. The counts and the withdrawn commands stay.
"""

from __future__ import annotations

import contextvars
import copy
import json
import logging
import queue
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from . import log_events, read_door, read_door_verdict, reply_judge

log = logging.getLogger(__name__)
_T = TypeVar("_T")

#: How many days a row stays. A digest can outlive a page that its owner deleted, so it does not stay for longer.
KEPT_DAYS = 14
#: How often a worker that goes on looks for rows that are older.
FORGET_SECONDS = 3600.0
#: How long a comparison waits for a moment in which no request runs, before it is given up.
QUIET_SECONDS = 1.0
#: The least time between two reckonings of the status, which reads all rows.
STATUS_SECONDS = 5.0
#: How many full comparisons of a command the running release needs here before the engine may answer it. Without any, nothing
#: forbids a command and nothing speaks for it either. So few find only a coarse fault, such as a wrong build or a store that
#: the engine reads badly. The comparisons before this cell's setting and the samples after it find the rare ones.
PROOF_READS = 20
#: How long until the store is tried again that could not be opened, or not be read.
RETRY_SECONDS = 60.0
#: How long the end of the worker waits for a read that nobody asked for.
STOP_SECONDS = 5.0


#: Why no command is served while nobody knows what the comparisons say.
UNREAD = "the comparisons are not read"


@dataclass(frozen=True)
class Engine:
    """What the engine answered, and what the files were when it was asked (``read_door_shadow.moment``)."""

    attempt: read_door.Attempt
    reply: Any
    before: tuple[Any, ...]
    took: float


@dataclass
class Pair:
    """One request of the owner's that both programs answer, and who asked it."""

    comparer: Comparer
    command: Any
    root: Path
    #: The very arguments of the call, by which the tool's wrapper finds its pair, and a copy that nobody else changes.
    given: dict[str, Any]
    origin: Any
    who: Any
    surface: Any
    rendering: str | None
    #: The engine's reply went to the caller, so Python is the one that is asked afterwards.
    sampled: bool
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    left: list[str] = field(default_factory=list)
    began: float = field(default_factory=time.monotonic)
    python: Any = None
    ended: float = 0.0
    engine: Engine | None = None

    def __post_init__(self) -> None:
        self.arguments = copy.deepcopy(self.given)

    @property
    def name(self) -> str:
        return self.command.name

    def listen(self) -> None:
        """Python begins to answer the caller. This context belongs to that one call."""
        self.left, self.began = [], time.monotonic()
        read_door.mark_into(self.left)

    def as_asked(self, ask: Callable[[], _T]) -> _T:
        """Run one read as the request itself: the same login, the same surface, and nothing else of its context. So no
        budget, row of the ledger or receipt of the caller's own request is charged for it."""
        from . import capabilities, cloud_origin, command_surface
        from .governance import principal

        def bound() -> _T:
            with (nullcontext() if self.surface is None else capabilities.active_surface(self.surface),
                  command_surface.rendering_scope(self.rendering), principal.request_scope(self.who),
                  principal.invocation_scope(), cloud_origin.bound(self.origin)):
                return ask()

        return contextvars.Context().run(bound)


class _Request:
    """The pairs of one HTTP request, until it ends. A tool can outlive its request, and a pair that it began then would
    hold the only place for ever."""

    def __init__(self) -> None:
        self.pairs: list[Pair] = []
        self._over, self._lock = False, threading.Lock()

    def take(self, pair: Pair) -> bool:
        with self._lock:
            if not self._over:
                self.pairs.append(pair)
            return not self._over

    def let_go(self, pair: Pair) -> bool:
        """Whether the pair was still this request's to give up. After its end somebody else frees the place."""
        with self._lock:
            if not self._over:
                self.pairs.remove(pair)
            return not self._over

    def end(self) -> list[Pair]:
        with self._lock:
            self._over = True
            return list(self.pairs)


#: The HTTP request of this context. None where no layer says when a reply has left.
_REQUEST: ContextVar[_Request | None] = ContextVar("evermatter_cell_request", default=None)


class AfterReply:
    """An ASGI layer around the worker: it begins each comparison once the reply of its request has left."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = _Request()
        token = _REQUEST.set(request)
        try:
            await self.app(scope, receive, send)
        except BaseException:
            for pair in request.end():
                pair.comparer.drop(pair, "reply_cut")
            raise
        finally:
            _REQUEST.reset(token)
        for pair in request.end():
            pair.comparer.begin(pair)


def _pair_of(arguments: dict[str, Any]) -> Pair | None:
    """The pair of the call that has these arguments."""
    request = _REQUEST.get()
    return None if request is None else next((pair for pair in request.pairs if pair.given is arguments), None)


def python_said(arguments: dict[str, Any], reply: Any) -> None:
    """Note the reply that Python gives the caller of this call: what the surface adds beside it, such as a notice, comes
    later, and is the same for both programs."""
    pair = _pair_of(arguments)
    if pair is not None and not pair.sampled:
        read_door.mark_into(None)
        pair.python, pair.ended = dict(reply) if isinstance(reply, dict) else reply, time.monotonic()


def _framed(reply: Any) -> bytes:
    """A reply in the frame that the judge reads, which MCP gives it on its way out."""
    from pydantic_core import to_jsonable_python

    shown = to_jsonable_python(reply)
    text = json.dumps(shown, ensure_ascii=False, separators=(",", ":"))
    return json.dumps({"jsonrpc": "2.0", "id": 0, "result": {
        "content": [{"type": "text", "text": text}], "structuredContent": shown}},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class _Stopped(Exception):
    """The worker ends."""


def forbids_on(found: dict[str, Any]) -> list[str]:
    """What keeps a command from the engine, by this cell's own comparisons in the running release. That the evidence is
    smaller than firm evidence would be is a warning, and keeps nothing back."""
    from .read_door_shadow import undecided

    few = f"too few comparisons here yet: {found['compared']} of {PROOF_READS}"
    return [*(why for why in found["blocks_a_switch"] if why not in found["warnings"]), *undecided(found),
            *([few] if found["compared"] < PROOF_READS else [])]


class Comparer(read_door_verdict.Withdrawals):
    """What one serving worker compares, one pair at a time, and which commands its engine may answer."""

    def __init__(self, root: Path, commands: tuple[str, ...]) -> None:
        super().__init__()
        from .read_door_ingress import Rest

        self.root, self.commands = Path(root), commands
        self._stopping = threading.Event()
        self._busy = False
        #: The rest of each command whose engine was late again and again. It counts for the callers and the comparisons.
        self._rests = {command: Rest() for command in commands}
        #: The rest of all comparisons while memory is short. The callers' own reads go on.
        self._short = Rest()
        self._next_sample = dict.fromkeys(commands, 0.0)
        #: What the next row takes along, so that no caller waits for the disk.
        self._uncompared: Counter[tuple[str, str]] = Counter()
        self._told: dict[str, dict[str, Any]] = {}
        #: What keeps each command from the engine. Nothing is known before the first reckoning.
        self._against = dict.fromkeys(commands, [UNREAD])
        self._reckoned, self._reckoning = float("-inf"), False
        #: When the thread reckons again with nobody asking.
        self._due = float("inf")
        self._forgot = float("-inf")
        self._budget: Any = None
        #: A pair to compare, or None for the status alone.
        self._jobs: queue.SimpleQueue[Pair | None] = queue.SimpleQueue()
        self._thread = threading.Thread(target=self._run, name="cell-read-compare", daemon=True)

    # -- what a request meets, on its own thread ---------------------------------------------------------------------

    def mode(self, command: str) -> str:
        """What the engine may do for this command now. ``on`` needs the consent of this cell's own comparisons, and until
        then the command runs in shadow. So does one that an earlier release gave back. Nobody knows which those are before
        the store is open, so until then Python answers all of them."""
        asked = read_door.switch(command)
        if self.shadow is None:
            return "off"
        gone = self.withdrawn.get(command)
        if asked != "on":  # Of a command in the shadow only a stop says that nothing is compared.
            return "off" if gone is not None and read_door_verdict.stops(gone) else asked
        if gone is not None and "release" not in gone:
            return "off"
        return "shadow" if gone is not None or self._against[command] else "on"

    def _against_return(self, command: str) -> list[str]:
        return self._against[command]

    def lets_in(self, command: str) -> bool:
        """Whether a caller waits for the engine now. While it rests, because it was late again and again, Python answers
        at once. ``ended`` takes the end of every read that this lets in."""
        with self._lock:
            return self._rests[command].lets_in()

    def ended(self, command: str, reason: str | None) -> None:
        with self._lock:
            self._rests[command].ended(reason)

    def _resting(self, command: str) -> dict[str, str] | None:
        """Why the comparisons of this command rest now, and until when."""
        return next((rest.as_json() for rest in (self._rests[command], self._short) if rest.lasts()), None)

    def python_answers(self, command: Any, root: Path, arguments: dict[str, Any], origin: Any, who: Any) -> None:
        """Python begins to answer this read of a command in shadow. Ask the engine too once its reply has left."""
        def listen() -> None:
            # The tool reads a collection once more that changed during its release checks, and then only that reply counts.
            pair = _pair_of(arguments) or self._claim(command, root, arguments, origin, who, sampled=False)
            if pair is not None:
                pair.listen()

        self._guarded("claim", listen)

    def sample(self, command: Any, root: Path, arguments: dict[str, Any], origin: Any, who: Any) -> Pair | None:
        """The pair for a read that the engine is about to answer, if Python is to be asked about that reply. Decided
        before anybody knows the reply."""
        if time.monotonic() < self._next_sample[command.name]:
            return None
        pairs: list[Pair | None] = []
        self._guarded("claim", lambda: pairs.append(self._claim(
            command, root, arguments, origin, who, sampled=True)))
        return pairs[0] if pairs else None

    def _claim(self, command: Any, root: Path, arguments: dict[str, Any], origin: Any, who: Any, *,
               sampled: bool) -> Pair | None:
        from . import capabilities, command_surface
        from .governance import raw_protection
        from .read_door_ingress import RESTING

        request = _REQUEST.get()
        # Another reader's request leaves no row and no count.
        if request is None or not raw_protection.is_owner(who):
            return None
        with self._lock:
            reason = ("stopped" if self._stopping.is_set() else RESTING if self._resting(command.name) is not None
                      else "slots" if self._busy else None)
            if reason is None:
                self._busy = True
        if reason is not None:
            if not sampled:
                self._count(command.name, reason)
            return None
        try:
            pair = Pair(self, command, Path(root), arguments, origin, who, capabilities.current_active_surface(),
                        command_surface.current_rendering(), sampled)
        except BaseException:
            self._free()
            raise
        if not request.take(pair):
            self._free()
            return None
        return pair

    def served(self, pair: Pair, engine: Engine | None) -> None:
        """Note the reply that the engine gives the caller, or that Python answers this one after all."""
        pair.engine = engine
        if engine is None and _REQUEST.get().let_go(pair):
            self._free()

    def begin(self, pair: Pair) -> None:
        """The reply has left. A call that ended without one says nothing of the engine."""
        if pair.engine is None and pair.ended == 0.0:
            self.drop(pair, "worker_failed")
        else:
            self._jobs.put(pair)

    def drop(self, pair: Pair, reason: str) -> None:
        self._miss(pair, reason)
        self._free()

    def _free(self) -> None:
        with self._lock:
            self._busy = False

    def _count(self, command: str, reason: str) -> None:
        with self._lock:
            self._uncompared[command, reason] += 1

    def _miss(self, pair: Pair, reason: str) -> None:
        """Count a pair that nobody compared. A served reply was no read of Python's, so it counts apart."""
        self._count(pair.name, read_door.MISSED_SAMPLE + reason if pair.sampled else reason)

    def status(self) -> dict[str, Any]:
        """What the comparisons say, from memory: the event loop asks for this. What came since is reckoned for the next
        time, on the comparer's own thread."""
        with self._lock:
            due = not self._reckoning and time.monotonic() - self._reckoned >= STATUS_SECONDS
            self._reckoning |= due
            withdrawn, told, against = dict(self.withdrawn), dict(self._told), dict(self._against)
            rests = {command: self._resting(command) for command in self.commands}
        if due:
            self._jobs.put(None)
        return {command: {
            "mode": self.mode(command), "forbids_on": against[command], "withdrawn": withdrawn.get(command),
            "rests": rests[command], **told.get(command, {})} for command in self.commands}

    # -- the comparer's own thread ------------------------------------------------------------------------------------

    def start(self) -> None:
        self._thread.start()

    def end(self) -> None:
        """Begin no comparison any more. A read of Python's that nobody waits for ends at its next check."""
        self._stopping.set()
        if (budget := self._budget) is not None:
            budget.deadline = 0.0
        self._jobs.put(None)

    def join(self) -> None:
        """Wait for the thread, which keeps what was counted before it ends."""
        if self._thread.is_alive():  # A worker that could not start has none.
            self._thread.join(STOP_SECONDS)

    def _run(self) -> None:
        from . import foreground_priority

        # Bulk work beside the requests: what Python reads here gives way to each of them.
        with foreground_priority.background_job():
            while not self._stopping.is_set() or not self._jobs.empty():  # A pair that still waits is counted.
                if self.shadow is None:
                    self._guarded("store", self._open)
                if self.shadow is not None and time.monotonic() - self._forgot >= FORGET_SECONDS:
                    self._guarded("forget", self._forget)
                self._guarded("status", self._reckon)
                try:
                    pair = self._jobs.get(timeout=RETRY_SECONDS if self.shadow is None else max(
                        0.0, min(self._due - time.monotonic(), FORGET_SECONDS)))
                except queue.Empty:
                    continue
                if pair is not None:
                    self._compare(pair)
            if self.shadow is not None:
                self._guarded("status", self._keep, [])
                self.shadow.close()

    def _guarded(self, part: str, step: Callable[..., Any], *given: Any) -> bool:
        try:
            step(*given)
        except _Stopped:
            raise
        except Exception as error:  # noqa: BLE001 - a comparison costs no caller anything, and the log gets no text of it
            log_events.log_event(log, logging.WARNING, "cell_read_comparison_failed",
                                 fields={"part": part, "error": type(error).__name__})
            return False
        return True

    def _open(self) -> None:
        from .read_door_shadow import Shadow

        shadow = Shadow(self.root)
        try:
            withdrawn = read_door_verdict.given_back(shadow)
        except BaseException:
            shadow.close()
            raise
        with self._lock:
            self.withdrawn, self.shadow = withdrawn, shadow

    def _forget(self) -> None:
        """Delete what may not be kept any more: the rows that are too old, and every row once no command is compared."""
        self._forgot = time.monotonic()
        if all(self.mode(command) == "off" for command in self.commands):
            self._keep([])
            self.shadow.forget_rows()
        else:
            self.shadow.forget_rows(before=time.time() - KEPT_DAYS * 24 * 3600)

    def _reckon(self) -> None:
        if self.shadow is None or time.monotonic() - self._reckoned < STATUS_SECONDS:
            return
        with self._lock:  # First, so that a failure is tried again the next time somebody asks.
            self._reckoned, self._reckoning = time.monotonic(), False
        self._due = self._reckoned + RETRY_SECONDS
        if self._unkept:
            self._guarded("withdrawal", self._keep_withdrawn)
        try:
            self._keep([])
            says = {command: self.shadow.this_release(command) for command in self.commands}
        except BaseException:  # What cannot be kept or read allows nothing.
            self._against = dict.fromkeys(self.commands, [UNREAD])
            raise
        against = {command: forbids_on(found) for command, found in says.items()}
        told = {command: self._in_numbers(found) for command, found in says.items()}
        with self._lock:
            self._against, self._told = against, told
        self._prove()
        self._due = float("inf")

    @staticmethod
    def _in_numbers(found: dict[str, Any]) -> dict[str, Any]:
        apart = Counter(found["not_compared"])
        apart.update({reason: part["count"] for reason, part in found["handed_back"].items()})
        return {
            "compared": found["compared"], "equal": found["same"]["count"],
            "different": found["differs"]["count"] + found["only_the_door_kept_back"],
            "undecided": found["undecided"], "not_compared": dict(apart.most_common()), "warnings": found["warnings"],
            # How long a caller would wait at most with the command on, and how many of these reads would be late then.
            "if_on_ms": {name: part for name, part in found["if_on_ms"].items() if name != "means"},
            "late_if_on": found["late_if_on"]}

    def _keep(self, reads: list[Any], **more: Any) -> None:
        """Write the rows, with what was counted since the last ones."""
        from .read_door_shadow import Tally

        with self._lock:
            counted, self._uncompared = self._uncompared, Counter()
        if not reads and not counted:
            return
        try:
            self.shadow.keep(reads, [Tally(command, reason, count) for (command, reason), count in counted.items()], **more)
        except BaseException:
            with self._lock:
                self._uncompared.update(counted)
            raise

    def _compare(self, pair: Pair) -> None:
        began = time.monotonic()
        try:
            if not self._guarded("pair", self._both, pair):
                self._miss(pair, "error")
        except _Stopped:
            self._miss(pair, "stopped")
        finally:
            now = time.monotonic()
            if pair.sampled:
                from .read_door_ingress import SAMPLE_PAUSE

                self._next_sample[pair.name] = now + SAMPLE_PAUSE * (now - began)
            self._due = min(self._due, self._reckoned + STATUS_SECONDS)
            self._free()
        if self.mode(pair.name) == "off" and self.shadow is not None:
            self._guarded("forget", self._forget)

    def _held_up(self) -> str | None:
        """Why nothing is compared now. Short memory rests the comparisons of every command for a minute."""
        from . import foreground_priority, media_brakes

        self._end_if_asked()
        if media_brakes.short_of_memory():
            with self._lock:
                self._short.ended("memory")
            return "memory"
        until = time.monotonic() + QUIET_SECONDS
        while foreground_priority.in_flight():
            if self._stopping.wait(0.02):
                raise _Stopped
            if time.monotonic() >= until:
                return "busy"
        return None

    def _both(self, pair: Pair) -> None:
        """Compare the reply that the caller got with the other program's, and ask both once more where the rule says so."""
        if (reason := self._held_up()) is not None:
            self._miss(pair, reason)
            return
        if pair.sampled:
            engine, asked = pair.engine, self._ask_python(pair)
            if asked is None:
                self._miss(pair, "login_ended")
                return
        else:
            engine = self._ask_engine(pair)
            ms = (pair.ended - pair.began) * 1000
            asked = self._worker_reply(_framed(pair.python), ms, pair.ended), pair.left
        held = self._settle(pair, engine, *asked, first=True, kept=False)
        if held is None:
            return
        from .read_door_shadow import moment

        earlier, kept = engine, held and engine.before == moment(self.root)
        if not kept:
            engine = self._ask_engine(pair, confirms=pair.sampled)
        if (asked := self._ask_python(pair)) is not None:  # Once the login has ended, the first result stands.
            self._settle(pair, engine, *asked, first=False, kept=kept, earlier=None if kept else earlier)

    def _settle(self, pair: Pair, engine: Engine, python: Any, left: list[str], *, first: bool, kept: bool,
                earlier: Engine | None = None) -> bool | None:
        """Keep what a pair of replies means. None when that is the last word. Otherwise both are asked once more, and the
        result says whether the engine's first reply is the one to compare again. ``earlier`` is that reply where the engine
        gave a second one.

        The worker has verified the caller, and no command here carries the notice of failed saves. So nothing remains here
        of the door's rules for those two."""
        from . import foreground_priority, read_door_shadow

        after = read_door_shadow.moment(self.root)
        attempt = engine.attempt
        moved = read_door_shadow.moved(engine.before, after, python) or attempt.reason.endswith("_moved")
        self._end_if_asked()
        foreground_priority.yield_to_foreground()
        compared, marks, behind = None, None, False
        if attempt.served or attempt.release_faults or attempt.kept_back:
            compared, marks = read_door_verdict.judged(
                attempt, b"" if engine.reply is None else _framed(engine.reply), python, engine.took,
                left=lambda: left, moved=moved)
            behind = compared.verdict == read_door_shadow.WORKER_BEHIND
            compared = read_door_shadow.settled(
                compared, moved=moved, marked=marks is not None, again=not first, at_once=pair.sampled or not first)
        wrong = [] if compared is None or not pair.sampled else read_door_shadow.forbidding(
            compared.verdict, compared.classes)
        decision = None
        if not first:
            decision, _doubted = read_door_verdict.second_word(
                compared, marks, wrong, served=attempt.served, sampled=pair.sampled, moved=moved, kept=kept,
                first=lambda: self.shadow.compared(pair.id), withdraw=lambda classes: self.withdraw(pair.name, classes))
            if decision is None and earlier is not None:
                decision = self._brought(pair, earlier, python, left)
        _words, digest = read_door_shadow.spelled(pair.name, pair.arguments)
        self._keep([read_door_shadow.Read(
            pair.name, copy=pair.id if first else uuid.uuid4().hex,
            reason=(read_door_shadow.SAMPLED if pair.sampled else None) if attempt.served else attempt.reason,
            compared=compared, moved=moved, input=digest, worker_ms=python.ms, door_ms=engine.took,
            timings=attempt.timings or None)], retry_of=None if first else pair.id, decision=decision)
        if not first or not read_door_verdict.asked_twice(compared, wrong, moved=moved):
            return None
        return read_door_verdict.waits_for_python(compared, behind=behind, moved=moved)

    def _brought(self, pair: Pair, earlier: Engine, python: Any, left: list[str]) -> Any:
        """What the first pair counts as once Python names each page too that only the engine named beside a change of the
        store: a pair that the change kept from being compared, without a possible page too many. None while that is open,
        also when a rule or a setting has changed since the engine was asked, because that may have opened the page."""
        from . import read_door_shadow

        first = self.shadow.compared(pair.id)
        if (first is None or first.verdict != read_door_shadow.STORE_MOVED or reply_judge.GOVERNANCE not in first.classes
                or not earlier.attempt.served or self._rules(earlier.before) != self._rules(read_door_shadow.moment(self.root))):
            return None
        now, _marks = read_door_verdict.judged(
            earlier.attempt, _framed(earlier.reply), python, earlier.took, left=lambda: left)
        if now.verdict not in read_door_shadow.JUDGED or reply_judge.GOVERNANCE in now.classes:
            return None
        return read_door_shadow.Compared(
            first.verdict, tuple(cls for cls in first.classes if cls != reply_judge.GOVERNANCE))

    def _rules(self, moment: tuple[Any, ...]) -> list[Any]:
        """The part of a ``moment`` that says what a caller may see, without the files of the stores."""
        from . import deferred_index
        from .collection_store import connection

        stores = tuple(path.name for path in (connection.store_path(self.root), deferred_index.store_path(self.root)))
        return [stamp for stamp in moment if not stamp[0].startswith(stores)]

    def withdraw(self, command: str, classes: list[str]) -> bool:
        kept = super().withdraw(command, classes)
        # The classes name fields of the reply by the service's own names, never a value or a name of the person's.
        log_events.log_event(log, logging.WARNING, "cell_read_withdrawn",
                             fields={"command": command, "classes": classes, "kept": kept})
        return kept

    def _end_if_asked(self) -> None:
        if self._stopping.is_set():
            raise _Stopped

    def _ask_engine(self, pair: Pair, *, confirms: bool = False) -> Engine:
        from . import cell_read_engine, read_door_shadow

        self._end_if_asked()
        before = read_door_shadow.moment(self.root)
        attempt = read_door.Attempt(command=pair.name, shadow=True, confirms=confirms)
        reply = pair.as_asked(lambda: cell_read_engine.ask(
            attempt, pair.command, pair.root, copy.deepcopy(pair.arguments), pair.origin))
        self.ended(pair.name, None if attempt.served else attempt.reason)
        return Engine(attempt, reply, before, attempt.elapsed_ms())

    def _ask_python(self, pair: Pair) -> tuple[Any, list[str]] | None:
        """What Python answers now, and what that read leaves to record. None when the login holds no longer."""
        from . import cli_ops, cloud_origin, command_surface, request_budget
        from .collection_store.governance import _StaleQueryHistoryProjection
        from .governance import principal

        self._end_if_asked()
        marks: list[str] = []

        def read() -> Any:
            if (not principal.cloud_owner_binding_matches(pair.origin.origin.cell_id)
                    or not cloud_origin.matches(principal.effective_principal())):
                return None
            read_door.mark_into(marks, again=b"again", unseen=True)
            with request_budget.bound_to(read_door.SETTLE_SECONDS) as budget, request_budget.checking_budget(budget):
                self._budget = budget
                self._end_if_asked()  # A stop before this line found no budget to end.
                for last in (False, True):
                    try:
                        released = read_door.command_dispatcher()(
                            pair.command, pair.root, **copy.deepcopy(pair.arguments))
                    except _StaleQueryHistoryProjection:
                        if last:
                            return b""
                    else:
                        break
                if isinstance(released, dict):
                    released = command_surface.as_shown(pair.command, pair.root, released, pair.arguments)
                return _framed(released)

        began, status = time.monotonic(), 200
        try:
            body = pair.as_asked(read)
        except request_budget.ReadBudgetExhausted:
            self._end_if_asked()
            body = b""
        except _Stopped:
            raise
        except Exception as error:  # noqa: BLE001 - a refusal is an answer too, and a fault says nothing of the engine
            refusal = cli_ops.public_refusal(error)
            status = 500 if refusal is None else 200
            body = b"-" if refusal is None else _framed({"error": {"code": str(refusal["code"])}})
        finally:
            self._budget = None
        if body is None:
            return None
        ended = time.monotonic()
        return self._worker_reply(body, (ended - began) * 1000, ended, status), marks

    @staticmethod
    def _worker_reply(body: bytes, ms: float, ended: float, status: int = 200) -> Any:
        """Python's reply as the judge takes it. An empty one did not come to its end."""
        from .read_door_shadow import WorkerReply

        return WorkerReply(status, bool(body), len(body), ms, ended, [], body)


def forget(root: Path) -> None:
    """Delete the rows of a worker that compares nothing. Python answers every read of it."""
    from .read_door_shadow import Shadow

    try:
        shadow = Shadow(root)
        try:
            shadow.forget_rows()
        finally:
            shadow.close()
    except Exception as error:  # noqa: BLE001 - the next start tries again, and this one serves
        log_events.log_event(log, logging.WARNING, "cell_read_comparison_failed",
                             fields={"part": "forget", "error": type(error).__name__})


def kept_here(root: Path) -> bool:
    """Whether an earlier worker of this cell kept a comparison."""
    from . import state_paths
    from .read_door_shadow import SIDECAR_NAME

    try:
        return (state_paths.vault_state_dir(root) / SIDECAR_NAME).exists()
    except Exception:  # noqa: BLE001 - nothing to forget where no state folder can be read
        return False
