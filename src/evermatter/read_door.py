"""The read door's contract: what the service manager, the ingress, the worker and the door itself share.

``evermatter-door`` is a process of its own beside the worker (design D10 of
``move-the-evermatter-core-to-rust``, which "D10" means throughout the read door). It answers an owner's page reads,
records queries, searches and recalls through the Rust read engine. The ingress offers it a matching request first. The door
either serves the request whole or *passes*: it writes nothing, and the ingress sends the same request to the worker, which answers
it as if no door existed. So a door that is off, warming, busy or gone costs the caller time at most, never an answer.

A command in ``shadow`` is answered by the worker alone, at once. The ingress sends the door a copy, which the door
answers as if it served it, and compares its reply with the worker's (``read_door_shadow``). Of the replies that a door
serves, the ingress has a sample compared in the same way, each one after it left.

This module imports nothing heavy: the manager and the ingress load it too. The process is ``read_door_process``, the
served flow ``read_door_serve`` and the link to the worker ``read_door_control``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

#: The reads over REST have their own switches, counts and withdrawals. Logs and receipts use the command itself.
RECALL = "activate_context"
RECALL_REST = "activate_context_rest"
SEARCH = "ask_memory"
SEARCH_REST = "ask_memory_rest"
RECORDS = "record_memory"
RECORDS_REST = "record_memory_rest"
REST_COMMANDS = {RECALL_REST: RECALL, SEARCH_REST: SEARCH, RECORDS_REST: RECORDS}
#: The commands a door can serve, each with its own switch (``switch``).
COMMANDS = ("read_memory", RECORDS, SEARCH, RECALL, *REST_COMMANDS)
#: The pass of a hook's fetch that asks for its person's saved level alone. Python answers it before it reads anything.
LEVEL_ALONE = "level_alone"
_SWITCH_PREFIX = "EVERMATTER_READ_DOOR_"
_SWITCH_MODES = frozenset({"off", "shadow", "on"})  # nosemgrep: ep-word-set -- the setting's own closed set of values
#: Where the worker listens for its door. Only the service manager sets it, and only while it supervises a door.
CONTROL_ENV = "EVERMATTER_READ_DOOR_CONTROL"
SOCKET_NAME = "read-door.sock"
CONTROL_SOCKET_NAME = "door-control.sock"
#: The exit status of a door whose worker took too long for a renewal (``read_door_control.RENEWAL_SECONDS``). It tells the
#: manager a busy worker from one that is gone.
WORKER_SLOW = 4
_CLIENT_META = "io.modelcontextprotocol/clientInfo"  # where an MCP request names its client
#: The door's own route on its private socket: its readiness, its routes and its counters.
STATUS_PATH = "/internal/read-door"

#: What the door says about a request it was offered: ``served``, or ``pass <reason> <ms>``. The ingress puts the
#: second form on the request it then sends to the worker, whose ledger row records it.
OUTCOME_HEADER = b"x-evermatter-internal-door"
SERVED = b"served"
#: Marks both ends of one shadowed read. To the worker it is the copy's id; to the door, the id and how many bytes of
#: the body are the request's own. What follows them is the worker's reply (``read_door_shadow.received``). When both
#: read once more, the worker also gets the word ``again``, and the door the id of the first copy. For a reply that the
#: door has served (``SAMPLE_HEADER``) the worker gets ``again`` at once, and the door the word ``served``.
SHADOW_HEADER = b"x-evermatter-internal-shadow"
#: On a request, the id under which the door is to keep its reply for a comparison with the worker's. On the reply, the
#: same id when the door keeps it, or ``memory`` when this machine is too short of that.
SAMPLE_HEADER = b"x-evermatter-internal-sample"
#: On the door's reply to the second copy of a recall: how many of the worker's milliseconds were a wait for the table of
#: titles (``WAITED``). The worker's own reply begins before that is known.
WAITED_HEADER = b"x-evermatter-internal-waited"
WAITED = "waited_ms:"
# Used only between the ingress and worker, on a replay whose delivery must leave no state.
VOCABULARY_HEADER = b"x-evermatter-internal-vocabulary"
VOCABULARY_BASIS = "vocabulary_basis:"
VOCABULARY_WON = "vocabulary_won"
VOCABULARY_UNREAD = "vocabulary_unread"
#: A selected reply that the door lost before comparison. The next copy carries the count with the other missed reads.
MISSED_SAMPLE = "sample_missed:"
#: On every request that the ingress offers: it compares some of the replies that the door serves. The ingress runs in the
#: launcher, and an upgrade replaces only the worker and the door. So an ingress without this may be an older one, under
#: which a wrong reply would go on unseen, and the door serves nothing for it.
COMPARES_HEADER = b"x-evermatter-internal-compares"
#: On every request that the ingress offers: when it stops waiting for the door, by ``time.monotonic``, which every process
#: of one machine reads alike. The worker answers after that, so the door then sends nothing and records nothing. An older
#: launcher sends no such header, and the door counts the time from when it got the request.
UNTIL_HEADER = b"x-evermatter-internal-until"

#: The one class of a command that its owner withdrew. One that the door withdrew has the classes of the wrong reply.
OWNER = "owner"

#: What a request may take in the door. Past it, and ``SILENCE_MS`` more, the ingress stops waiting. A caller whose engine
#: is late waits for both and then for the worker's whole answer, so a longer budget makes the slowest reads slower.
BUDGET_MS = 1000
#: What a copy of a request may take. It keeps nobody waiting, and the time that it needed says which budget a caller
#: should have (``read_door_shadow``, ``if_on_ms``).
COPY_MS = 5000
#: The commands with a budget of their own for a caller. A late engine costs its limit and the worker's time, so a search
#: and a recall get a limit well past the engine's own slow tail. The hook's recall gets the little that its caller can
#: wait for.
BUDGETS_MS = {SEARCH: 2000, SEARCH_REST: 1000, RECALL: 2000, RECALL_REST: 300}
#: Those are the least. While the worker itself needs longer for a command over MCP, a read may take as long in the door as
#: the worker lately took on average (``read_door_ingress.DoorUpstream.limit_ms``): a caller that gives up on the door
#: sooner only waits longer. This is the most, and so what a hung engine can cost, however slow the worker is.
MOST_MS = 3000
SILENCE_MS = 200
#: The names with a shorter one. The hook of a coding agent waits 800 ms in all for its context
#: (``SESSION_CONTEXT_BUDGET_SECONDS``), so a door that passes its recall leaves the worker half of that,
#: with ``SEND_MS`` for a reply on its way.
SILENCES_MS = {RECALL_REST: 90}
#: What the door leaves of either wait for a finished reply to reach the ingress.
SEND_MS = 10
#: How long past its own part of the budget the engine may answer before the door gives it up.
ENGINE_LATE_MS = 100
#: The largest request body the ingress holds back for a door; a larger one goes straight to the worker.
BODY_BYTES = 64 * 1024
#: How many callers' requests the door serves at a time. Most of that time a read waits for the engine or for a turn on a
#: processor, so there may be more of them than processors. What they hold in memory sets the bound: each has its reply
#: here, and a connection with its page cache in the engine.
SLOTS = 4
#: The largest reply of the worker's that the ingress copies for a comparison, and so the largest one that a door serves:
#: it never sends what no shadow could judge.
REPLY_BYTES = 2 * 1024 * 1024
#: The pass of a shadowed read whose two replies differ beside a change that may explain it, and of a served reply that
#: was wrong: both read once more.
AGAIN = "again"
#: How long the door may take to compare a shadowed read and to keep the result, once the worker's reply ended.
SETTLE_SECONDS = 10.0

#: The worker's status for a caller that proved no identity. Its request says nothing of any reader's use.
NOT_LET_IN = (401, 403)


def is_canary(body: bytes) -> bool:
    """Whether the service's own canary sent this MCP request. It reads as the owner, but not for the owner."""
    from .recall_canary import CANARY_CLIENT_NAME

    try:
        return json.loads(body)["params"]["_meta"][_CLIENT_META]["name"] == CANARY_CLIENT_NAME
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


def switch(command: str) -> str:
    """``off`` (default), ``shadow`` or ``on`` for one command. Any other value is off."""
    value = os.environ.get(f"{_SWITCH_PREFIX}{command.upper()}", "").strip().lower() or "off"
    return value if value in _SWITCH_MODES else "off"


def command_of(name: str | None) -> str | None:
    """The command that runs for one of ``COMMANDS``."""
    return REST_COMMANDS.get(name, name)


def name_of(command: str, *, rest: bool) -> str:
    """The door's name for a command that is asked for over MCP, or over ``rest``."""
    return f"{command}_rest" if rest and f"{command}_rest" in REST_COMMANDS else command


def asks_level_alone(command: str | None, headers: Iterable[tuple[bytes, bytes]], body: bytes) -> bool:
    """Whether a hook asks over REST for its person's saved level and nothing else. The worker answers that before it
    reads anything, so neither the ingress nor the door has anything to wait for."""
    from .hook_cadence_carrier import HEADER, ONLY_HEADER

    said = {name.lower(): value for name, value in headers}
    if command != RECALL_REST or any(said.get(name.encode("ascii")) != b"1" for name in (HEADER, ONLY_HEADER)):
        return False
    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return isinstance(asked, dict) and not str(asked.get("turn") or "").strip()


def asks_records(body: bytes) -> bool:
    """Whether a request to the path of ``record_memory`` over REST asks for a read that the door can answer. The same path
    takes the saves of records, and the worker alone gets those, with every other action."""
    from .read_door_records import ACTIONS

    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        return False
    action = asked.get("action") if isinstance(asked, dict) else None
    return isinstance(action, str) and action in ACTIONS


def commands_in(*modes: str) -> tuple[str, ...]:
    """The commands whose switch is in one of ``modes``."""
    return tuple(command for command in COMMANDS if switch(command) in modes)


def budget_ms(command: str | None, *, copy: bool = False) -> int:
    """What a request for ``command`` may take in the door at least, or a copy of one at most."""
    return COPY_MS if copy else BUDGETS_MS.get(command or "", BUDGET_MS)


def silence_ms(command: str | None) -> int:
    """How long past the budget of ``command`` the ingress still waits for the door."""
    return SILENCES_MS.get(command or "", SILENCE_MS)


@dataclass(frozen=True)
class Routes:
    """The requests a ready door asks for, each with its command: MCP tools by their public name, and REST paths."""

    tools: Mapping[str, str] = field(default_factory=dict)
    paths: Mapping[str, str] = field(default_factory=dict)

    def may_take(self, scope: dict[str, Any]) -> bool:
        """Whether the body is worth reading: decided on the method and the path alone."""
        path = scope.get("path")
        return scope.get("method") == "POST" and (path in self.paths or path == "/mcp" and bool(self.tools))

    def command(self, scope: dict[str, Any], body: bytes) -> str | None:
        """The command that this request asks for, when the door wants it."""
        if not self.may_take(scope):
            return None
        if scope["path"] in self.paths:
            command = self.paths[scope["path"]]
            return command if command != RECORDS_REST or asks_records(body) else None
        try:
            call = json.loads(body)
        except (ValueError, RecursionError):
            return None
        params = call.get("params") if isinstance(call, dict) and call.get("method") == "tools/call" else None
        name = params.get("name") if isinstance(params, dict) else None
        return self.tools.get(name) if isinstance(name, str) else None

    def as_json(self) -> dict[str, dict[str, str]]:
        return {"tools": dict(self.tools), "paths": dict(self.paths)}

    @classmethod
    def from_json(cls, value: Any) -> Routes | None:
        return cls(dict(value["tools"]), dict(value["paths"])) if value else None


@dataclass
class Attempt:
    """One request in the door, from its first byte to its outcome."""

    started: float = field(default_factory=time.monotonic)
    #: When the ingress stops waiting for it (``UNTIL_HEADER``), if the ingress said so. Nobody waits for a copy.
    until: float | None = None
    #: What it asks for, once that is known.
    command: str | None = None
    #: True once the reply may leave: every check passed and the receipt, if one was due, is committed.
    served: bool = False
    reason: str = "not_dispatched"
    #: A run of the whole flow that ends as a pass before its receipt, to warm this process.
    rehearsal: bool = False
    #: A copy of a request that the worker answers: the whole flow runs, and nothing it makes leaves this process.
    shadow: bool = False
    #: The reply is compared with the worker's after it left, so the read also notes what a shadow notes.
    sampled: bool = False
    #: The second look at a served reply that was wrong: a copy that waits for its place in the door.
    confirms: bool = False
    #: True once the caller proved to be the owner and the request one of the reads that this door answers.
    owners: bool = False
    #: For a comparison, what the release check and the filter kept back of the engine's reply: the place of each part by
    #: its mark, which the worker makes of the same part when it keeps it back too.
    kept_back: dict[str, str] = field(default_factory=dict)
    #: Failures of the engine's own release evidence, independent of the worker.
    release_faults: tuple[str, ...] = ()
    release_paths: frozenset[str] = frozenset()
    vocabulary: tuple[str | None, bool] | None = None
    #: The worker's eligibility before it counted its own recall.
    upkeep_due: bool = False
    episode_due: bool = False
    fit_marks: list[str] = field(default_factory=list)
    #: For the comparison of a recall: whether the engine says that its own reply was cut short.
    cut_short: bool = False
    context_receipt: dict[str, Any] | None = None
    due_rows: list[dict[str, Any]] = field(default_factory=list)
    #: For the comparison of a recall: whether the release check let a page go that a reply names by this name.
    lets_go: Callable[[str], bool] | None = None
    #: What the worker records for this request, handed over only after its reply left.
    intents: list[dict[str, Any]] = field(default_factory=list)
    #: For the comparison of a served recall: what it leaves to record in the worker's form. Its ``intents`` hold a log
    #: row of the door's own instead, which the worker's own read has no mark of.
    noted: list[dict[str, Any]] | None = None
    #: How to give back what this reply claimed, when it does not leave after all (``read_door_recall.told_once``).
    taken: list[Callable[[], Any]] = field(default_factory=list)
    #: How long each part of it took, in milliseconds (``lap``), in this order: ``arrive`` (its body and its route),
    #: ``sign_in``, ``trace``, ``call`` (to the tool's thread), ``place`` (a reader place and the read gate), ``frame``
    #: (what the engine is asked with) and in it ``saves`` (the wait for those of the same login), ``engine`` or, when it
    #: gave no answer, ``no_engine``, ``filter`` (with the release check), ``receipt``, ``back`` (from that thread),
    #: ``reply`` (the sign-in's second look and the reply's own checks) and ``send``. A read that ends as a pass ends in
    #: ``pass``, which holds what was left of the part that it ended in.
    timings: dict[str, float] = field(default_factory=dict)
    #: When the last of those parts ended.
    lapped: float = 0.0
    #: The owner's fixed credential that came through the tunnel with this request, for the worker to log once the reply
    #: left. No part of what a comparison reads.
    transit: str | None = None

    def elapsed_ms(self) -> float:
        return (time.monotonic() - self.started) * 1000

    def lap(self, part: str) -> None:
        """End one part of the time in the door here. It takes what passed since the part before it ended, and a second
        lap of the same name adds to the first. So the parts of a read make up its whole time, whatever ran in it."""
        now = time.monotonic()
        self.timings[part] = self.timings.get(part, 0.0) + (now - max(self.lapped, self.started)) * 1000
        self.lapped = now

    def remaining_ms(self) -> float:
        """What is left of the budget. The ingress says when it ends: it may give a read more than the least, and a door
        that stood still gets its request late."""
        if self.until is not None:
            return (self.until - time.monotonic()) * 1000 - silence_ms(self.command)
        return budget_ms(self.command, copy=self.shadow or self.rehearsal) - self.elapsed_ms()

    def late(self, needs_ms: float = 0) -> bool:
        """Whether the ingress stops waiting before ``needs_ms`` more have passed. The worker answers then."""
        return self.remaining_ms() < needs_ms - silence_ms(self.command)

    def take_back(self) -> None:
        """Undo what a reply claimed that does not leave."""
        while self.taken:
            self.taken.pop()()

    def leave(self, kind: str, **intent: Any) -> None:
        """Leave the worker something to record once this reply left. The worker of a shadow recorded its own."""
        if not self.shadow:
            self.intents.append({"kind": kind, **intent})

    def note_receipt(self, _root: Any, *, event_type: str, payload: Mapping[str, Any], **_how: Any) -> None:
        """Note what the receipt of a compared read says, as ``left_to_record`` marks the worker's own."""
        self.intents.append({"kind": "receipt", "event": event_type, "payload": payload})


#: The request this context serves in the door process; None in every other process.
ATTEMPT: ContextVar[Attempt | None] = ContextVar("evermatter_read_door_attempt", default=None)


def lap(part: str) -> None:
    """End one part of the time of the request that this context serves in the door (``Attempt.lap``)."""
    if (attempt := ATTEMPT.get()) is not None:
        attempt.lap(part)


#: The pass of a call that no core answers, such as a save. Python then serves its own work and stands in for nobody.
NOT_A_READ = "not_a_read"

#: Ends that say nothing about the engine: the request was not an owner's read. No share and no list of the reads that
#: were handed back counts them.
OUTSIDE = ("not_dispatched", "not_owner", NOT_A_READ)  # nosemgrep: ep-word-set -- the door's own reasons


def most_costly_first(lines: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The reads that were handed back, by what they cost: the count times the worker's mean time for the ``timed``
    ones. A line without a time stands last, because nobody knows its cost."""
    return sorted(lines, key=lambda line: (
        line["timed"] == 0, -line["count"] * (line["mean_worker_ms"] or 1), line["command"], line["reason"]))


#: Why the door passed the request this context serves in the worker, as the span its ledger row carries.
PASSED: ContextVar[dict[str, Any] | None] = ContextVar("evermatter_read_door_passed", default=None)
_PASS = re.compile(rb"pass ([a-z_]{1,40}) ([0-9]{1,6}(?:\.[0-9])?)")  # nosemgrep: ep-word-regex -- the header's own form


def header(scope: Mapping[str, Any], name: bytes) -> bytes | None:
    """The one value of an internal header, or None when there is none, or more than one."""
    values = [value for found, value in scope.get("headers") or () if found == name]
    return values[0] if len(values) == 1 else None


def waits_until(scope: Mapping[str, Any]) -> float | None:
    """When the ingress that offers this request stops waiting, or None when it did not say."""
    try:
        return float(header(scope, UNTIL_HEADER) or b"")
    except ValueError:
        return None


def pass_header(reason: str, ms: float) -> tuple[bytes, bytes]:
    return OUTCOME_HEADER, f"pass {reason} {ms:.1f}".encode("ascii")


def pass_reason(value: bytes) -> str | None:
    found = _PASS.fullmatch(value)
    return None if found is None else found[1].decode("ascii")


#: What the read that this context serves in the worker leaves to record, for the shadow that asked for it.
_LEFT: ContextVar[list[str] | None] = ContextVar("evermatter_read_door_left", default=None)
#: When that read began, in Unix seconds.
_BEGAN: ContextVar[float | None] = ContextVar("evermatter_read_door_began", default=None)
#: Whether the service itself asks, only to compare the two readers: ``again``, or ``anew`` when the read repeats a recall
#: that was compared. Empty for a caller's own read.
_AGAIN: ContextVar[bytes] = ContextVar("evermatter_read_door_again", default=b"")
VOCABULARY_REPLAY: ContextVar[tuple[str | None, bool] | None] = ContextVar("evermatter_vocabulary_replay", default=None)
#: The shadowed reads' marks by the copy's id, with the time at which each read ended. The door asks for its copy's
#: once the worker's reply is whole, and never later than ``SETTLE_SECONDS`` after it. They are kept that long however
#: many reads come: a door that finds none takes what only it kept back for a governance difference.
_left: OrderedDict[str, tuple[list[str], list[float]]] = OrderedDict()
_COPY = re.compile(rb"([0-9a-f]{16})(?: (again|anew))?")  # nosemgrep: ep-word-regex -- the header's own form


#: The scores of a hit that each process computes from the vectors for itself and rounds to this last place, in which two
#: of them can differ. A search's log row is compared without them. The order of the hits is compared, and so is every
#: score that a reply shows (``reply_judge``).
COMPUTED_SCORES, SCORE_PLACE = ("vector_score", "clip_score"), 0.0001
QUERY_ROWS = "query_rows:"
FIT_BASIS = "recall_fit_basis:"
#: The reply as the fit itself made it, field by field. Notices, the transport and the connector only add to it later, so
#: ``since_fit`` finds what they added by difference.
FIT_RESULT = "recall_fit_result:"
FIT_CUT = "recall_fit_cut"
CONTEXT_RECEIPT = "context_receipt:"
#: Stands for the receipt when the worker could not write or change its own row of a recall.
RECEIPT_UNWRITTEN = CONTEXT_RECEIPT + "unwritten"


def context_receipt(marked: str) -> None:
    if (marks := _LEFT.get()) is not None:
        marks[:] = [mark for mark in marks if not mark.startswith(CONTEXT_RECEIPT)]
        marks.append(marked)


def mark(intent: Mapping[str, Any]) -> str:
    """What two processes compare of one thing that a read left to record: its kind and a digest, never its text."""
    if "top_k" in intent:
        intent = {**intent, "top_k": [
            {**row, "signals": {name: value for name, value in row["signals"].items() if name not in COMPUTED_SCORES}}
            for row in intent["top_k"]]}
    text = json.dumps(intent, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return f"{intent['kind']}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]}"


def log_marks(intent: Mapping[str, Any]) -> list[str]:
    """The mark of an intent, and for a search the scores of its hits, which that mark leaves out."""
    digest = mark(intent)
    if "top_k" not in intent:
        return [digest]
    # The row of a semantic unit names no page.
    rows = [[_line_digest(row["path"] or ""), row["signals"]] for row in intent["top_k"]]
    return [digest, QUERY_ROWS + json.dumps(rows, separators=(",", ":"), sort_keys=True)]


#: What a worker marks when it holds no current resolver of links: it then shows the stored text of a page's links, and
#: says that it did not check them for pictures. The engine reads its rows, so it always does both.
COLD_TITLES = "python_cold_titles"
#: What every reader marks that asked for that resolver and got none (``find.borrow_query_resolver``). A recall chooses,
#: orders and completes its leads by it, so without it they may be other ones than the engine's, or say less.
COLD_LEADS = "python_cold_leads"
#: What a worker marks when its own search or recall was cut: it was still starting up, ran out of time, or one of
#: its methods failed. Its reply is then no measure of the engine's. The engine's own recall gets the same mark.
CUT_SEARCH = "python_cut_search"
#: What a worker marks when its clock stopped the counts of a search's categories. The engine counts without that clock.
CUT_COUNTS = "python_cut_counts"
#: What a search marks when its words name somebody and it could not look up whom: the worker was still starting up, had no
#: current list of the vault's entities, or a page changed meanwhile. It then says nothing of them.
COLD_REFERENTS = "python_cold_referents"
#: What a recall marks when it served the map of an earlier build. The engine reads the rows as they stand, so this reply
#: is no measure of the engine's until the worker was asked once more without that map (``asked_anew``).
BEHIND = "python_behind"


def left_to_record(kind: str, **intent: Any) -> bool:
    """Mark what this read leaves to record, when a shadow asked. The writers of those rows call it. True for a read
    that nobody but the shadow asked for: a row that counts the use of a page then leaves it out. Its receipt stays."""
    marks = _LEFT.get()
    if marks is not None:
        marks.extend(log_marks({"kind": kind, **intent}))
    return asked_again()


def left_behind() -> None:
    """Mark that this recall served the map of an earlier build, when a shadow asked."""
    marks = _LEFT.get()
    if marks is not None:
        marks.append(mark({"kind": BEHIND}))


def left_waited(ms: float) -> None:
    """Mark how long this read waited for something that another thread made."""
    if (marks := _LEFT.get()) is not None:
        marks.append(f"{WAITED}{ms:.0f}")


def has_left(kind: str) -> bool:
    """Whether this read marked ``kind`` before, without a field of its own."""
    return mark({"kind": kind}) in (_LEFT.get() or ())


def marking() -> bool:
    """Whether a shadow asked what this read leaves to record."""
    return _LEFT.get() is not None


def vocabulary_mark(previous: str | None) -> None:
    if (marks := _LEFT.get()) is not None:
        marks.append(VOCABULARY_BASIS + json.dumps(previous, ensure_ascii=True, separators=(",", ":")))


def vocabulary_basis(marks: Iterable[str]) -> tuple[str | None, bool] | None:
    state = next((entry.removeprefix(VOCABULARY_BASIS) for entry in marks if entry.startswith(VOCABULARY_BASIS)), None)
    return None if state is None else (json.loads(state), mark({"kind": VOCABULARY_WON}) in marks)


def vocabulary_replay(raw: bytes | None) -> tuple[str | None, bool] | None:
    if raw is None or len(raw) > 160:
        return None
    try:
        previous, won = json.loads(raw)
    except (ValueError, TypeError):
        return None
    return (previous, won) if (previous is None or isinstance(previous, str)) and type(won) is bool else None


def fit_basis(packet: dict[str, Any], appended: dict[str, Any], limit: int) -> str | None:
    """What one fit was made from: a digest of the packet and its room, and one of its new vocabulary alone.

    Two correct packets differ in the receipt that each reader mints and in the clock of each read, so neither counts here.
    The comparison looks at both by itself."""
    attempt = ATTEMPT.get()
    if not marking() and (attempt is None or not (attempt.shadow or attempt.sampled)):
        return None
    from . import reply_volatile, served_context, vocabulary_delta

    now = time.time()
    began = _BEGAN.get() if attempt is None else now - attempt.elapsed_ms() / 1000
    inputs = served_context.without_receipt(vocabulary_delta.without_block(packet))
    # Times that a caller asked for are measured anew by each reader, and only one of the two may hold them
    # (`read_door_recall._drops_timings`). The size only counts the rest, which is digested already.
    inputs = {name: value for name, value in inputs.items() if name != "timings"}
    if isinstance(budget := inputs.get("budget"), dict):
        inputs["budget"] = {name: value for name, value in budget.items() if name != "serialized_chars"}
    inputs = reply_volatile.normalise({"reply": inputs}, observed=None if began is None else (began, now))["reply"]
    return FIT_BASIS + ":".join(map(_value_digest, ([inputs, appended, limit], packet.get(vocabulary_delta.SCOPE))))


def fit_result(reply: dict[str, Any]) -> str:
    """The witness of a fitted reply: a digest of each field, and the length of a text, behind which more words can follow."""
    return FIT_RESULT + json.dumps(
        {name: [_value_digest(value), len(value) if isinstance(value, str) else None] for name, value in reply.items()})


def since_fit(reply: Any, marks: Iterable[str]) -> dict[str, Any] | None:
    """What ``reply`` holds that its fit did not make: fields, and the words behind a fitted text. None when the rest is not
    what the fit made, or nothing says what that was."""
    made = next((json.loads(entry.removeprefix(FIT_RESULT)) for entry in marks if entry.startswith(FIT_RESULT)), None)
    if made is None or not isinstance(reply, dict) or made.keys() - reply.keys():
        return None
    later = {name: value for name, value in reply.items() if name not in made}
    for name, (digest, length) in made.items():
        value = reply[name]
        if length is not None and isinstance(value, str) and (words := value[length:]):
            # A text without a full stop gets one before the next sentence, which says nothing of that sentence.
            value, later[name] = value[:length], f".{words.removeprefix('.')}"
        if _value_digest(value) != digest:
            return None
    return later


def note_fit(basis: str | None, reply: dict[str, Any], cut: bool) -> None:
    if basis is None:
        return
    proof = [basis, fit_result(reply), *([mark({"kind": FIT_CUT})] if cut else ())]
    if (marks := _LEFT.get()) is not None:
        marks.extend(proof)
    if (attempt := ATTEMPT.get()) is not None:
        attempt.fit_marks = proof


def asked_again() -> bool:
    return bool(_AGAIN.get())


def asked_anew() -> bool:
    """Whether this read repeats the comparison of a recall. It then answers from what the store holds now, and from no earlier build
    that this process still serves to callers."""
    return _AGAIN.get() == b"anew"


#: The marks of what a release kept back: a page of its reply, or a line that the filter took out of one. The shadow
#: compares these with the door's own, apart from what the read leaves to record.
WITHHELD, FILTERED = "withheld", "filtered"
FILTERED_LINE = "filtered_line"
#: The marks of the pages that a cut to its caller's size took out of the worker's recall. The caller may see them, so an
#: engine whose own reply was cut elsewhere shows nothing too much with one.
CUT_OUT = "cut_out"
#: What a reply says of its own size. A filter counts it again, and two processes may differ in it for another reason.
SIZES = ("used_chars", "serialized_chars")  # nosemgrep: ep-word-set -- the reply's own field names


def _removed(before: Any, after: Any) -> Iterator[tuple[str, str, str, int]]:
    if before == after:
        return
    kept = Counter((location, line) for location, _, line in _lines(after))
    seen: Counter[tuple[str, str]] = Counter()
    for location, place, line in _lines(before):
        key = location, line
        seen[key] += 1
        if seen[key] > kept[key]:
            yield location, place, line, seen[key] - kept[key]


def filtered(before: Any, after: Any) -> dict[str, str]:
    """Mark each removed line by its source location and occurrence, without keeping the line."""
    return {mark({"kind": FILTERED, "line": line, "place": location, "copy": copy}): f"{FILTERED} {place}"
            for location, place, line, copy in _removed(before, after)}


def _lines(value: Any, location: str = "$", place: str = "$") -> Iterator[tuple[str, str, str]]:
    from .reply_judge import entry_identity, name

    if isinstance(value, Mapping):
        for key, item in value.items():
            if key not in SIZES:
                yield from _lines(item, f"{location}.{json.dumps(key)}", f"{place}.{name(key)}")
    elif isinstance(value, (list, tuple)):
        counts: Counter[tuple[str, str]] = Counter()
        for index, item in enumerate(value):
            if (identity := entry_identity(item)) is not None:
                counts[identity] += 1
                slot = f"{json.dumps(identity)}:{counts[identity]}"
            else:
                slot = str(index)
            yield from _lines(item, f"{location}[{slot}]", f"{place}[]")
    elif isinstance(value, str):
        for line in value.split("\n"):
            yield location, place, line


#: A type, a state or a date. Any page can have one, so the word alone tells of none. The cost: a line that is one such word
#: and is the title of a hidden page (``north-quay``) leaves no mark either. An engine that shows that word in another
#: place then counts as different there, but not as showing what the release took out.
_ANY_PAGES_WORD = re.compile(r"[a-z0-9_-]{1,20}")  # nosemgrep: ep-word-regex -- the form of such a value


def left_filtered(before: Any, after: Any) -> None:
    """Keep transient marks for the worker's own filter, including a bounded prefix proof for copied lines."""
    if (marks := _LEFT.get()) is not None:
        for location, _, line, copy in _removed(before, after):
            marks.append(mark({"kind": FILTERED, "line": line, "place": location, "copy": copy}))
            if line.strip() and _ANY_PAGES_WORD.fullmatch(line) is None:
                marks.append(f"{FILTERED_LINE}:{len(line)}:{_line_digest(line[:4])}:{_line_digest(line)}")


def _value_digest(value: Any) -> str:
    return _line_digest(json.dumps(value, ensure_ascii=False, default=str))


def _line_digest(line: str) -> str:
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def shows_filtered(before: Any, after: Any, marks: Iterable[str]) -> bool:
    """A filtered line must not reappear inside another line or at another location."""
    removed: dict[int, dict[str, set[tuple[int, str]]]] = {}
    for entry in marks:
        if entry.startswith(f"{FILTERED_LINE}:"):
            _, size, prefix, digest = entry.split(":", 3)
            length = int(size)
            removed.setdefault(min(4, length), {}).setdefault(prefix, set()).add((length, digest))
    if not removed:
        return False

    def excerpts(value: Any) -> Counter[tuple[str, str]]:
        found: Counter[tuple[str, str]] = Counter()
        for location, _, line in _lines(value):
            for prefix_length, prefixes in removed.items():
                for offset in range(len(line) - prefix_length + 1):
                    for length, digest in prefixes.get(_line_digest(line[offset:offset + prefix_length]), ()):
                        if length <= len(line) - offset and _line_digest(line[offset:offset + length]) == digest:
                            found[location, digest] += 1
        return found

    return bool(excerpts(after) - excerpts(before))


def left_out(whole: Any, reply: Any) -> None:
    """Mark each page that ``whole`` names and the worker's ``reply`` no longer does, when a shadow asked."""
    marks = _LEFT.get()
    if marks is not None:
        from .reply_judge import only_named

        marks.extend(mark({"kind": CUT_OUT, "name": name}) for name in only_named(whole, reply))


def marks_of(copy: str) -> list[str] | None:
    """What the worker's own read left to record, or None when nothing is known of that copy."""
    marks, _ended = _left.pop(copy, (None, None))
    return marks


def _forget_left() -> None:
    while _left:
        _marks, ended = next(iter(_left.values()))
        if not ended or time.monotonic() - ended[0] <= SETTLE_SECONDS:
            return
        _left.popitem(last=False)


class DoorNoted:
    """The worker's outermost ASGI layer while it has a door. It keeps why the door passed a request, and for a
    shadowed one what the read leaves to record."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        copies = header(scope, SHADOW_HEADER)
        if copies is not None and (copy := _COPY.fullmatch(copies)):
            marks, ended = [], []
            _forget_left()
            _left[copy[1].decode("ascii")] = marks, ended
            token, again, began = _LEFT.set(marks), _AGAIN.set(copy[2] or b""), _BEGAN.set(time.time())
            replay = VOCABULARY_REPLAY.set(vocabulary_replay(header(scope, VOCABULARY_HEADER)) if copy[2] else None)
            try:
                await self.app(scope, receive, send)
            finally:
                _BEGAN.reset(began)
                _AGAIN.reset(again)
                _LEFT.reset(token)
                VOCABULARY_REPLAY.reset(replay)
                ended.append(time.monotonic())
            return
        value = header(scope, OUTCOME_HEADER)
        found = None if value is None else _PASS.fullmatch(value)
        if found is None:
            await self.app(scope, receive, send)
            return
        # The door's time ended before this worker's clock started, so the row's total does not hold it.
        token = PASSED.set({"name": f"door.pass.{found[1].decode()}", "ms": float(found[2])})
        try:
            await self.app(scope, receive, send)
        finally:
            PASSED.reset(token)


#: The secrets that the door needs: what a caller's login is checked against, the manager's proof of a local caller, and
#: the lease credential, with which a records read asks the coordinator who owns the collection store.
_NEEDED_SECRETS = frozenset({  # nosemgrep: ep-word-set -- the product's own setting names
    "EVERMATTER_CLOUD_CELL_TOKEN", "EVERMATTER_INTERNAL_INGRESS_KEY", "EVERMATTER_JWT_SIGNING_KEY",
    "EVERMATTER_OAUTH_STORAGE_TOKEN", "EVERMATTER_REST_API_KEY", "EVERMATTER_WRITER_LEASE_TOKEN", "GITHUB_CLIENT_SECRET",
})
#: How the name of a setting that holds a secret ends.
_SECRET = re.compile(  # nosemgrep: ep-word-regex -- the form of a setting's name
    r".*(?<!_PUBLIC)_(?:CREDENTIALS?|DSN|KEY|PASSPHRASE|PASSWORD|SECRET|TOKEN)", re.IGNORECASE)


def environment(inherited: Mapping[str, str]) -> dict[str, str]:
    """The worker's environment without the secrets that the door has no use for: it writes nothing, uploads nothing,
    loads no model and takes no lease."""
    from .env_compat import names_for

    return {name: value for name, value in inherited.items()
            if _SECRET.fullmatch(name) is None or not _NEEDED_SECRETS.isdisjoint(names_for(name))}


def forget_secrets() -> None:
    """Drop the same secrets from this process, which a settings file brought back."""
    kept = environment(os.environ)
    for name in [name for name in os.environ if name not in kept]:
        del os.environ[name]


_dispatcher: Callable[..., Any] | None = None


def enter(dispatch: Callable[..., Any]) -> None:
    """Declare this process the door. Every command it is asked for goes to ``dispatch``, never to a leaf."""
    global _dispatcher
    _dispatcher = dispatch


def in_door() -> bool:
    return _dispatcher is not None


def command_dispatcher() -> Callable[..., Any]:
    """What the MCP and REST surfaces dispatch a command through: the door's own dispatcher inside the door, else
    the worker's, read from its module on every call."""
    if _dispatcher is not None:
        return _dispatcher
    from . import writer_lease

    return writer_lease.invoke_command
