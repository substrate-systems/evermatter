"""The request-scoped deadline an MCP tool call carries, and its reserves.

Deliberately a leaf, for the same reason `call_spans` is one: the stages that
have to consult the budget live in `find`, `context_pack` and `writer_lease`,
and a budget that could only be imported by `command_surface` would be a bound
nothing on the hot path could read.

What this exists to prevent is work that completes after the caller has gone.
The serving host's ledger carries `ask_memory` rows running minutes against a
client that waits sixty seconds: the work finished, the conversation had
already marked the tool dead, and nothing in the row said which stage spent the
time. What it costs when it fires wrongly is a narrower result for a call that
would have finished a few seconds late — and that result says so, in a `budget`
block naming exactly what was left out, so the caller can re-ask narrower. The
payer is the caller who asked for a heavy option, which is the right payer.

The numbers below are PROVISIONAL. They were chosen from the ledger's stage
spans, and the `recall.*` spans this change adds are the instrument for tuning
them; the first live week's rows are the follow-up, not another guess.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from queue import Empty, Queue
from typing import Literal, Protocol, TypeVar

_log = logging.getLogger(__name__)

#: The origin's own bound, below both the ChatGPT connector's 60-second tool
#: timeout and the direct tunnel's 100-second cap. A configurable edge should
#: also time out before the client; the origin must leave room for delivery
#: before whichever outer timeout expires first.
MCP_REQUEST_BUDGET_SECONDS = 50.0
#: Kept back from the deadline for serializing and delivering a terminal, so a
#: committed write is reported rather than raced.
DELIVERY_RESERVE_SECONDS = 5.0
#: Warm cross-encoder over the rerank candidate prefix. A budgeted search never loads a cold reranker inside
#: itself (`bounded_rerank.admit`), so there is no cold reserve: a load costs more than any reserve could cover.
RERANK_RESERVE_SECONDS = 8.0
#: Deep context pack assembly.
PACK_RESERVE_SECONDS = 10.0
#: Graph neighbourhood enrichment inside the pack.
GRAPH_ENRICH_RESERVE_SECONDS = 5.0
#: `op_activate_context`'s own budget when no MCP-dispatch budget is already
#: bound — the REST and CLI doors, where `current()` is always None because
#: `RequestBudget` is otherwise bound in exactly one place, the MCP request
#: context. Set just above the longest shipped client timeout so a request
#: every shipped client has already abandoned stops server-side too, instead
#: of continuing to spend server time nobody is waiting for: the shipped
#: auto-activation hook's REST rung times out at 4.0s and its CLI rung at
#: 5.0s (`REST_TIMEOUT_SECONDS`/`CLI_TIMEOUT_SECONDS` in
#: `_hooks/evermatter_retrieve_nudge.py`).
ACTIVATION_DOOR_BUDGET_SECONDS = 6.0
#: Minimum headroom `working_set.budget_exhausted` requires before starting
#: the NEXT activation stage boundary. Every other budget consumer in this
#: module gates on a named reserve (`can_afford(PACK_RESERVE_SECONDS)` and
#: friends) rather than "any positive number of milliseconds", because 1ms of
#: remaining budget is enough to START a stage but never enough to finish
#: one. One constant covers every activation boundary, including the guard;
#: there is no per-stage tuning.
ACTIVATION_STAGE_RESERVE_SECONDS = 1.0
#: Provisional cost of the final guard's exact-byte recheck of one candidate-only source. It is checked
#: against the guard's `ms` in the activation log.
GUARD_LIGHT_RECHECK_SECONDS = 0.1
#: Items of one CPU-bound activation loop between two checks of the budget: often enough that a starved
#: loop over thousands of rows stops soon after its deadline, rarely enough that the checks cost nothing.
CHECKPOINT_EVERY = 256
#: The conversation stage is optional enrichment: it starts only with the flat
#: stage reserve AND its own worst-case cost (its p95 budget, 60 ms) to spare,
#: so a request running short gives it up first and is compiled exactly as
#: without a conversation, never failed over it.
CONVERSATION_STAGE_RESERVE_SECONDS = ACTIVATION_STAGE_RESERVE_SECONDS + 0.06
#: Provisional headroom for optional categorical task matching plus completion.
#: Validate its task allowance against scoped query spans before delivery. Skipping
#: this optimisation preserves baseline context instead of risking a late packet.
TASK_UNITS_RESERVE_SECONDS = ACTIVATION_STAGE_RESERVE_SECONDS + 2.0
#: Kept back from the task method search for what must follow it: ordering, links and the projection of
#: every lead. On a 13,000-page vault the warm projection of 12 leads took 2.3 s and links 0.7 s
#: (`include_timings`, 2026-11-09), while one cold method search ran 41 s and left the leads unprojected,
#: so the whole task context was dropped. The search stops this far before the request's deadline.
TASK_PROJECTION_RESERVE_SECONDS = ACTIVATION_STAGE_RESERVE_SECONDS + 4.0
#: The largest share of a request's budget that reserve may take. The 6 s activation door keeps 1.5 s, so a
#: steady-state method search (0.4-0.7 s for two queries on the same vault) still runs there.
TASK_PROJECTION_RESERVE_SHARE = 0.25
#: What an activation may spend inside its request's deadline when the operator sets one with the variable.
#: Unset, an activation runs on its request's deadline: a nearer one stops the turn slice's compile (mostly in
#: the conversation carry) where the request's own deadline lets the call serve its slice and leads late.
ACTIVATION_BUDGET_SECONDS: float | None = None
ACTIVATION_BUDGET_ENV_VAR = "EVERMATTER_ACTIVATION_BUDGET_SECONDS"


def task_context_reserve() -> float:
    """Seconds the turn slice leaves for task discovery, so that a slow slice cannot spend the whole budget and
    leave the call with the map alone. It is the projection reserve's own share of the current budget (1.5 s on
    the 6 s door); none when no budget is bound."""
    budget = current()
    if budget is None:
        return 0.0
    return min(TASK_PROJECTION_RESERVE_SECONDS, budget.seconds * TASK_PROJECTION_RESERVE_SHARE)


def registers_reserve() -> float:
    """Seconds that must be left for the vocabulary registers of the served profiles to start.

    They cost a small part of the second that every other stage asks for, and they come last: held to that second, a
    recall that served a profile late never served its register. The rest stays for the terminal filter after them.
    """
    budget = current()
    return 0.0 if budget is None else min(0.5, budget.seconds / 12)


#: The share of a request's own budget, and its ceiling in seconds, that the standing-rules block may spend inside the
#: turn slice's hold. The block runs before task discovery, so its cap comes out of time discovery would otherwise
#: have; the 6 s activation door gives it 0.6 s.
STANDING_RULES_SHARE = 0.1
STANDING_RULES_MAX_SECONDS = 1.0


def standing_rules_seconds() -> float:
    """Seconds the standing-rules block may spend: a share of the request's own budget, not of a hold's shorter
    child, so a hold that is already short does not shrink the cap twice; the ceiling when no budget is bound."""
    budget = current()
    if budget is None:
        return STANDING_RULES_MAX_SECONDS
    return min(STANDING_RULES_MAX_SECONDS, budget.request.seconds * STANDING_RULES_SHARE)


#: The same for the block of fitting lines, which runs after every other block of lines: the 6 s door gives it 0.3 s.
FITTING_LINES_SHARE = 0.05
FITTING_LINES_MAX_SECONDS = 0.5


def fitting_lines_seconds() -> float:
    """Seconds that the block of fitting lines may spend, as `standing_rules_seconds` counts them."""
    budget = current()
    if budget is None:
        return FITTING_LINES_MAX_SECONDS
    return min(FITTING_LINES_MAX_SECONDS, budget.request.seconds * FITTING_LINES_SHARE)


def task_projection_reserve(leads: int) -> float:
    """Seconds the task method search leaves for projecting `leads` found leads; none when there are none."""
    return task_context_reserve() if leads > 0 else 0.0

#: Operators may lengthen or shorten the origin budget. Clients may not: the
#: client that most needs the bound is the one that cannot be trusted to set
#: it, and a per-call knob would move the tool-surface fingerprint for a
#: control almost nobody should touch.
BUDGET_ENV_VAR = "EVERMATTER_MCP_REQUEST_BUDGET_SECONDS"

#: Reconcile-class commands are exempt: their terminal IS the derived state and
#: `wait_for_graph_sync` joins unbounded by design. Same predicate the writer
#: lease already applies at `joins_unbounded_graph`, kept here so the two
#: cannot drift into disagreeing about what "reconcile-class" means.
RECONCILE_CLASS_TOOLS = frozenset({"reconcile"})
RECONCILE_MODE_TOOLS = frozenset({"maintain_memory"})

_BUDGET: ContextVar[RequestBudget | None] = ContextVar(
    "exomem_request_budget", default=None
)

_RESOLUTION_LOCK = threading.Lock()
#: Per setting, `(raw env value, resolved seconds)` for the last value resolved. The cache
#: is what makes the malformed-value warning ONE warning rather than one per
#: call: a typo in a deployed variable must be visible, not a log flood.
_RESOLVED: dict[str, tuple[str | None, float]] = {}


def reset_resolution_cache() -> None:
    """Drop the memoized overrides. For tests that change the environment."""
    with _RESOLUTION_LOCK:
        _RESOLVED.clear()


def _setting_seconds(name: str, default: float | None, env: Mapping[str, str] | None) -> float | None:
    """The seconds that variable `name` sets, falling back to `default` on nonsense."""
    source = os.environ if env is None else env
    raw = source.get(name)
    with _RESOLUTION_LOCK:
        cached = _RESOLVED.get(name)
        if cached is not None and cached[0] == raw:
            return cached[1]
        resolved = default
        if raw is not None:
            try:
                candidate = float(str(raw).strip())
            except (TypeError, ValueError):
                candidate = float("nan")
            if math.isfinite(candidate) and candidate > 0.0:
                resolved = candidate
            else:
                _log.warning(
                    "%s=%r is not a positive number of seconds; %s",
                    name,
                    raw,
                    "binding no budget" if default is None else f"falling back to the {default:.1f}s default",
                )
        _RESOLVED[name] = (raw, resolved)
        return resolved


def budget_seconds(env: Mapping[str, str] | None = None) -> float:
    """The configured origin budget, falling back to the default on nonsense."""
    seconds = _setting_seconds(BUDGET_ENV_VAR, MCP_REQUEST_BUDGET_SECONDS, env)
    assert seconds is not None  # the request budget always has a default
    return seconds


def activation_budget_seconds(env: Mapping[str, str] | None = None) -> float | None:
    """The activation budget the operator set, or None when none is set or the value is nonsense."""
    return _setting_seconds(ACTIVATION_BUDGET_ENV_VAR, ACTIVATION_BUDGET_SECONDS, env)


def is_reconcile_class(tool: str | None, arguments: Mapping[str, object] | None) -> bool:
    """Whether this dispatch is a reconcile-class maintenance call."""
    name = str(tool or "")
    if name in RECONCILE_CLASS_TOOLS:
        return True
    if name in RECONCILE_MODE_TOOLS and isinstance(arguments, Mapping):
        return str(arguments.get("mode") or "") == "reconcile"
    return False


#: What all pauses of one budget may take together (`RequestBudget.paused`). Far above the cost of deciding a full page
#: of links, and low enough that no single read holds a worker for long.
PAUSED_SECONDS = 60.0


class RequestBudget:
    """What is left of one MCP call's wall clock, and what it already cost.

    Mutable and shared by reference on purpose. A stage that skips itself runs
    deep inside FastMCP's threadpool, where setting a ContextVar would not
    propagate back to the middleware that writes the ledger row — but mutating
    the object the copied context already points at does. That is the same
    bridge the failure breadcrumb and the phase timers use, for the same
    reason, and it is why `note_skipped` mutates rather than rebinding.
    """

    __slots__ = ("seconds", "deadline", "request", "commit_started", "_paused", "_left", "_releasing", "_skipped",
                 "_truncated", "_lock")

    def __init__(self, *, seconds: float, entry: float | None = None) -> None:
        self.seconds = float(seconds)
        started = time.monotonic() if entry is None else float(entry)
        self.deadline = started + self.seconds
        #: The budget of the whole call. A child that `leaving` or `capped` binds keeps its call's, so work that must
        #: outlive a part's nearer deadline can still stop at the call's own (`request_overrun`).
        self.request: RequestBudget = self
        #: Whether a write in this call has taken the vault mutation boundary (`commit_may_start`).
        self.commit_started = False
        self._paused = 0.0
        self._left = False
        self._releasing = False
        self._skipped: list[str] = []
        self._truncated: list[str] = []
        self._lock = threading.Lock()

    def remaining(self) -> float:
        """Seconds left, clamped at zero: a passed deadline is not negative time."""
        return max(0.0, self.deadline - time.monotonic())

    @contextmanager
    def paused(self) -> Iterator[None]:
        """Leave what runs here out of this budget, for work whose cost must not show in what the budget cuts.

        The budget has the same time left afterwards. All its pauses share `PAUSED_SECONDS`; work past that meets the
        same end as an exhausted budget. A caller of the whole request keeps its own deadline.
        """
        left, began = self.remaining(), time.monotonic()
        self.deadline = began + max(0.0, PAUSED_SECONDS - self._paused)
        try:
            yield
        finally:
            ended = time.monotonic()
            self._paused += ended - began
            self.deadline = ended + left

    def can_afford(self, reserve: float) -> bool:
        """Whether a stage costing at most `reserve` seconds still fits."""
        return self.remaining() >= float(reserve)

    def leave(self) -> bool:
        """Mark that the caller answers without this call's result. False when the call already gives out its result."""
        call = self.request
        with call._lock:
            if not call._releasing:
                call._left = True
            return call._left

    def begin_release(self) -> bool:
        """Mark that this call starts to give out what is given only once. False when the caller has left."""
        call = self.request
        with call._lock:
            if not call._left:
                call._releasing = True
            return call._releasing

    def note_skipped(self, stage: str) -> None:
        """Record a stage that never started because it could not be afforded."""
        name = str(stage)
        with self._lock:
            if name not in self._skipped:
                self._skipped.append(name)

    def note_truncated(self, stage: str) -> None:
        """Record a stage that started, hit the deadline, and stopped early."""
        name = str(stage)
        with self._lock:
            if name not in self._truncated:
                self._truncated.append(name)

    @property
    def skipped(self) -> list[str]:
        with self._lock:
            return list(self._skipped)

    @property
    def truncated(self) -> list[str]:
        with self._lock:
            return list(self._truncated)

    def yielded(self) -> bool:
        """Whether the budget actually cost the caller anything."""
        with self._lock:
            return bool(self._skipped or self._truncated)

    def as_response_block(self) -> dict[str, object] | None:
        """The advisory `budget` block, or None when nothing was left out.

        Omitted when nothing was skipped so the default response shape is
        byte-identical to the unbudgeted one: a block that always appeared
        would be a schema change for every client, to say nothing happened.
        """
        if not self.yielded():
            return None
        return {
            "applied": True,
            "seconds": self.seconds,
            "remaining_ms_at_return": int(self.remaining() * 1000.0),
            "skipped": self.skipped,
            "truncated": self.truncated,
        }

    def as_ledger_block(self) -> dict[str, object]:
        """The row's `budget`: names and milliseconds, never query content.

        Unconditional, unlike the response block. The asymmetry is deliberate:
        the response block is a message to a client and must not appear to
        report a problem where there was none, while the row is an operator's
        instrument for tuning the PROVISIONAL reserves — and "50 seconds, 400
        left, nothing skipped" is exactly the reading that says a reserve is
        about to start costing calls. `truncated` names stages that returned part of
        their answer; the call ledger keeps only the fields it fixes, and the
        activation log keeps this block whole.
        """
        return {
            "seconds": round(self.seconds, 3),
            "remaining_ms": int(self.remaining() * 1000.0),
            "skipped": self.skipped,
            "truncated": self.truncated,
        }


def current() -> RequestBudget | None:
    """The in-flight call's budget, or None off the MCP dispatch path."""
    return _BUDGET.get()


def delivery_deadline() -> float:
    """The monotonic time a media read must finish by: the call's deadline (else a fresh budget) less the delivery reserve."""
    budget = current()
    deadline = budget.deadline if budget is not None else time.monotonic() + budget_seconds()
    return deadline - DELIVERY_RESERVE_SECONDS


def set_current(budget: RequestBudget | None):
    """Bind a budget for the current context; returns the reset token."""
    return _BUDGET.set(budget)


def reset_current(token) -> None:
    _BUDGET.reset(token)


def can_afford(reserve: float) -> bool:
    """True when there is no budget at all, or the reserve fits inside it."""
    budget = current()
    return True if budget is None else budget.can_afford(reserve)


def note_truncated(stage: str) -> None:
    """Record on the call's budget, when one is bound, that `stage` started and stopped at its deadline."""
    budget = current()
    if budget is not None:
        budget.note_truncated(stage)


def _past_deadline() -> RequestBudget | None:
    """The call's budget when its deadline has passed, else None, with no budget bound or time left."""
    budget = current()
    return budget if budget is not None and budget.remaining() <= 0 else None


def skipped_at_deadline(stage: str, *, reserve: float = 0.0) -> bool:
    """Record a skip if the stage cannot start before the deadline and leave its reserve."""
    budget = current()
    if budget is None or budget.remaining() > reserve:
        return False
    budget.note_skipped(stage)
    return True


def cut_at_deadline(stage: str) -> bool:
    """`skipped_at_deadline` for a stage that has started: whether to stop it, recorded as truncated.

    A stage that reads in units, such as the dataset value lane's cards, asks before each unit.
    """
    budget = _past_deadline()
    if budget is None:
        return False
    budget.note_truncated(stage)
    return True


def caller_left() -> bool:
    """Whether the caller was answered without this call's result."""
    budget = current()
    return budget is not None and budget.request._left  # noqa: SLF001 - this module's own class


def begin_release() -> None:
    """Stop here when the caller was answered without this call's result (`RequestBudget.begin_release`).

    A call passes this before it gives out what is given only once, such as an upkeep notice.
    """
    budget = current()
    if budget is not None and not budget.begin_release():
        raise ReadBudgetExhausted()


def commit_may_start() -> bool:
    """Whether this call's write may take the mutation boundary to start its commit.

    A write whose preparation outlived the call's deadline is refused before its commit, so its client
    hears back while it still listens. Only the call's first commit is refused: once one has begun,
    a later one belongs to the same write and always runs. Without a budget every commit runs.
    """
    budget = current()
    if budget is None:
        return True
    call = budget.request
    return call.commit_started or time.monotonic() <= call.deadline


def note_commit_started() -> None:
    """Record that this call's write took the mutation boundary, so no later commit of it is refused."""
    budget = current()
    if budget is not None:
        budget.request.commit_started = True


def request_overrun() -> float:
    """Seconds the whole call is past its own deadline, whatever nearer one a part of it runs under; 0 before it
    or without a budget."""
    budget = current()
    return 0.0 if budget is None else max(0.0, time.monotonic() - budget.request.deadline)


@contextmanager
def _running_until(parent: RequestBudget, deadline: float, now: float | None = None) -> Iterator[None]:
    """Run under a child budget that ends at `deadline`; the parent also learns what the child skipped or cut."""
    now = time.monotonic() if now is None else now
    child = RequestBudget(seconds=max(0.0, deadline - now), entry=now)
    child.request = parent.request
    token = set_current(child)
    try:
        yield
    finally:
        reset_current(token)
        for stage in child.skipped:
            parent.note_skipped(stage)
        for stage in child.truncated:
            parent.note_truncated(stage)


@contextmanager
def leaving(reserve: float) -> Iterator[None]:
    """Run an optional part of the call on a deadline `reserve` seconds before the call's own.

    Stage checks cooperate with this deadline; a synchronous stage can overrun the reserve.
    Skips and truncations are recorded on the parent budget too, so its response names them.
    Without a bound budget nothing changes.
    """
    parent = current()
    if parent is None:
        yield
        return
    with _running_until(parent, parent.deadline - float(reserve)):
        yield


@contextmanager
def capped(seconds: float) -> Iterator[None]:
    """Run an optional call on its own budget of `seconds`, ending a stage reserve before the call's own deadline.

    The call's own deadline always wins when it is nearer. Skips and truncations are recorded on the
    parent budget too. Without a bound budget nothing changes: only a request that carries a deadline
    has one to stay beneath.
    """
    parent = current()
    if parent is None:
        yield
        return
    # One clock read, so a child that gets its whole cap reports exactly `seconds`.
    now = time.monotonic()
    deadline = min(parent.deadline - ACTIVATION_STAGE_RESERVE_SECONDS, now + float(seconds))
    with _running_until(parent, deadline, now):
        yield


@contextmanager
def apart(seconds: float) -> Iterator[RequestBudget]:
    """`capped`, for a part whose cut is its own business: what it skips or cuts is recorded on its own budget alone.

    The call's record of cuts changes what the whole reply says of itself. A part that states its own gaps, and that
    must change nothing else, runs here. It is bound without a request's budget too, so its cap always holds.
    """
    parent, now = current(), time.monotonic()
    deadline = now + max(0.0, float(seconds))
    if parent is not None:
        deadline = min(deadline, parent.deadline - ACTIVATION_STAGE_RESERVE_SECONDS)
    own = RequestBudget(seconds=max(0.0, deadline - now), entry=now)
    if parent is not None:
        own.request = parent.request
    token = set_current(own)
    try:
        yield own
    finally:
        reset_current(token)


@contextmanager
def bound_to(seconds: float | None) -> Iterator[RequestBudget]:
    """Run under the call's budget, cut to end `seconds` from now when that is nearer; `None` cuts nothing.

    For work whose own limit is shorter than the request's, such as a hold of the vault's boundary that a waiting
    writer is refused for once it is overdue. The cut budget is the bound one, so a reader that this work calls
    (`find`, a lexical read, a wait for a build) obeys it too. A call with no budget, such as the import filer's,
    gets a fresh one of the usual length. Skips and truncations are recorded on the parent too.
    """
    parent = current()
    if parent is not None and (seconds is None or seconds >= parent.remaining()):
        yield parent
        return
    parent = parent or RequestBudget(seconds=budget_seconds())
    now = time.monotonic()
    deadline = parent.deadline if seconds is None else min(parent.deadline, now + max(0.0, seconds))
    with _running_until(parent, deadline, now):
        yield current()


@contextmanager
def window(seconds: float) -> Iterator[RequestBudget]:
    """Run under a budget of `seconds` from now, whatever the call has left of its own.

    For a step that a write must finish before it can commit, such as a relationship proof. Under
    `bound_to` a call deadline that the earlier stages already spent leaves such a step nothing, so
    it refuses at once and discards the preparation before it. For a save that the write intake can
    queue, the call's own deadline still decides whether the commit may start (`commit_may_start`);
    this step bounds only its own wait.
    """
    parent = current() or RequestBudget(seconds=budget_seconds())
    now = time.monotonic()
    with _running_until(parent, now + max(0.0, seconds), now):
        yield current()


class ReadBudgetExhausted(BaseException):
    """Stop owned read work without converting interruption into a fallback scan."""


class StageCut(ReadBudgetExhausted):
    """An optional stage stopped itself at the deadline (`stop_at_deadline`); the stage's owner catches it."""


def stop_at_deadline(stage: str) -> None:
    """`cut_at_deadline` for a stage too deep to return early: end it with `StageCut`, not with a value."""
    if cut_at_deadline(stage):
        raise StageCut()


_READ_CHECKPOINT: ContextVar[ReadCheckpoint | None] = ContextVar(
    "exomem_read_checkpoint", default=None
)


class ReadCheckpoint:
    """The same allowance on the caller and its accepted read batches."""

    #: Whether the allowance starts only when the store thread takes the read (``take``).
    starts_on_take = False
    #: Whether a store reader opened under the allowance waits, within it, for a brief SQLite lock.
    waits_for_store_locks = False

    def __init__(self, budget: RequestBudget, *, bound_disclosure: bool = False,
                 bound_store_reads: bool = False, store_sql_steps: int | None = None,
                 wait_for_store_read_slot: bool = False, wait_for_coordinator_slot: bool | None = None,
                 parent: ReadCheckpoint | None = None, queued: bool = False,
                 waits_for_store_locks: bool | None = None, leaves_at_deadline: bool = False) -> None:
        self.budget = budget
        self.bound_disclosure = bound_disclosure
        self.bound_store_reads = bound_store_reads
        self.wait_for_store_read_slot = wait_for_store_read_slot
        # Whether a coordinator sample waits, within the allowance, for the sole passive-read slot. It is separate
        # from the final-release wait above, which marks one stage of a read; a read on its own thread waits at every stage.
        self.wait_for_coordinator_slot = wait_for_store_read_slot if wait_for_coordinator_slot is None \
            else wait_for_coordinator_slot
        self._store_sql_steps = store_sql_steps
        self._parent = parent
        if parent is not None:
            self.bound_disclosure |= parent.bound_disclosure
            self.bound_store_reads |= parent.bound_store_reads
            self.wait_for_store_read_slot |= parent.wait_for_store_read_slot
            self.wait_for_coordinator_slot |= parent.wait_for_coordinator_slot
            self.waits_for_store_locks = parent.waits_for_store_locks
        if waits_for_store_locks is not None:
            self.waits_for_store_locks = waits_for_store_locks
        # Whether the allowance is a read's that queued for the store thread. That read never holds the thread
        # waiting for the coordinator's slot or for the governance store's lock: every write queued behind it
        # would wait too.
        self.queued = queued or parent is not None and parent.queued
        if self.queued:
            self.wait_for_coordinator_slot = False
        # Whether the caller leaves at the allowance's end while the store thread still runs the read. It then waits
        # only for a disclosure receipt that the read has begun to commit, and the read begins none once it has left.
        self._commit_gate = threading.Lock() if leaves_at_deadline else None
        self._committing_disclosure = False
        self._disclosure_cancelled = False

    def remaining(self) -> float:
        remaining = self.budget.remaining()
        return remaining if self._parent is None else min(remaining, self._parent.remaining())

    def __call__(self) -> None:
        if self._parent is not None:
            self._parent()
        if self.remaining() <= 0 or (self._store_sql_steps is not None and self._store_sql_steps <= 0):
            raise ReadBudgetExhausted()

    def store_sql_progress(self, steps: int) -> None:
        if self._parent is not None:
            self._parent.store_sql_progress(steps)
        if self._store_sql_steps is not None:
            self._store_sql_steps -= steps

    def result_ready(self) -> None:
        """Check the allowance before returning the completed read, unless the read has begun to commit its disclosure.

        A caller that waited for that commit takes the result that it released.
        """
        if not self._committing_disclosure:
            self()

    def begin_receipt_append(self, *, releases_result: bool) -> None:
        """Check the allowance before appending a receipt at the release boundary."""
        if self._commit_gate is None:
            self()
            return
        with self._commit_gate:
            self()
            if self._disclosure_cancelled:
                raise ReadBudgetExhausted()
            if releases_result:
                self._committing_disclosure = True

    def completion_requires_wait(self) -> bool:
        """Whether a caller must wait for accepted work to unwind at its deadline."""
        if self._commit_gate is None:
            return True
        with self._commit_gate:
            if not self._committing_disclosure:
                # The caller is leaving. A worker that has not begun disclosure cannot start it.
                self._disclosure_cancelled = True
            return self._committing_disclosure

    def take(self) -> None:
        """Start an allowance that ``starts_on_take``; the store thread calls this as it takes the read."""

    def for_queue(self) -> ReadCheckpoint:
        """This allowance for the read's run on the store thread, once it queues there (``queued``)."""
        return self if self.queued else ReadCheckpoint(self.budget, parent=self, queued=True)


_Result = TypeVar("_Result")


class _BlockingSlots(Protocol):
    def acquire(self, *, timeout: float) -> bool: ...

    def release(self) -> None: ...


class BlockingCallTimeout(TimeoutError):
    """The caller's bounded wait expired before dispatch, at admission, or during work."""

    def __init__(self, phase: Literal["budget", "slot", "work"]) -> None:
        super().__init__()
        self.phase = phase


def bounded_blocking_call(
    operation: Callable[[], _Result], *, remaining: Callable[[], float], slots: _BlockingSlots, wait_for_slot: bool = True,
    slot_seconds: float | None = None, thread_name: str | None = None,
) -> _Result:
    """Limit the caller's wait and keep a slot until blocking I/O actually ends.

    `slot_seconds` bounds the wait for a slot when it is shorter than the remaining time. `thread_name` names
    the worker thread, so a thread sample can tell whose work it is.
    """
    seconds = remaining()
    wait = (seconds if slot_seconds is None else min(seconds, slot_seconds)) if wait_for_slot else 0
    if seconds <= 0:
        raise BlockingCallTimeout("budget")
    if not slots.acquire(timeout=wait):
        raise BlockingCallTimeout("slot")
    result: Queue[_Result | BaseException] = Queue(maxsize=1)

    def run() -> None:
        value: _Result | BaseException
        try:
            value = operation()
        except BaseException as error:  # noqa: BLE001 - deliver worker failure to the waiting caller
            value = error
        finally:
            slots.release()
        result.put(value)

    try:
        threading.Thread(target=run, name=thread_name, daemon=True).start()
    except BaseException:
        slots.release()
        raise
    try:
        value = result.get(timeout=max(0, remaining()))
    except Empty as error:
        raise BlockingCallTimeout("work") from error
    if remaining() <= 0:
        raise BlockingCallTimeout("work")
    if isinstance(value, BaseException):
        raise value
    return value


def current_checkpoint() -> ReadCheckpoint | None:
    return _READ_CHECKPOINT.get()


def nearest_checkpoint() -> ReadCheckpoint | None:
    """The read checkpoint for the nearest deadline in force, or None when no budget is bound.

    The bound checkpoint when it ends no later than the current budget; otherwise one for that budget,
    child of the bound one so it keeps that one's store and disclosure bounds. A checkpoint bound
    outside `leaving` or `bound_to` would let reads run into the reserve the inner budget keeps.
    """
    check = current_checkpoint()
    budget = current()
    if budget is None or (check is not None and check.budget.deadline <= budget.deadline):
        return check
    return ReadCheckpoint(budget, parent=check)


def checkpoint_for_queue() -> ReadCheckpoint | None:
    """The current allowance in the form that a read carries onto the store thread's queue (``ReadCheckpoint.for_queue``).

    That form never holds the thread waiting for a slot or a lock, and an allowance that ends at its deadline is
    already queued, so it keeps its own disclosure commit gate.
    """
    check = current_checkpoint()
    return None if check is None else check.for_queue()


def store_read_checkpoint() -> ReadCheckpoint | None:
    check = current_checkpoint()
    return check if check is not None and check.bound_store_reads else None


def store_read_lock(lock):
    """Keep passive store reads within their allowance when a lock is held."""
    return locked(lock) if store_read_checkpoint() is not None else lock


def checkpoint() -> None:
    check = current_checkpoint()
    if check is not None:
        check()


@contextmanager
def checking(check: ReadCheckpoint | None) -> Iterator[None]:
    token = _READ_CHECKPOINT.set(check)
    try:
        yield
    finally:
        _READ_CHECKPOINT.reset(token)


@contextmanager
def checking_budget(budget: RequestBudget) -> Iterator[None]:
    """Read checks that stop the block when `budget` ends: a fresh checkpoint over it, ignoring any bound one."""
    with checking(ReadCheckpoint(budget)):
        yield


@contextmanager
def optional_read(stage: str, *, reserve: float = 0.0) -> Iterator[bool]:
    """Keep the caller's reserve through an optional read, including its store waits.

    `reserve` is held back for the caller after the read. A caller that already holds its time back,
    such as an activation stage inside the task context's hold, passes none. Start with the unavailable
    result and replace it only after the read succeeds.
    """
    if skipped_at_deadline(stage, reserve=reserve):
        yield False
        return
    with leaving(reserve):
        budget = current()
        check = current_checkpoint()
        if budget is not None:
            # A store reader opens with a brief lock wait, which `_budgeted_reader` bounds by this
            # checkpoint's remaining time (the reserve already taken): a lock held a moment must not
            # turn the optional block unavailable while time is left.
            check = ReadCheckpoint(
                budget, parent=check, bound_store_reads=True, waits_for_store_locks=True,
            )
        with checking(check):
            try:
                yield True
            except ReadBudgetExhausted:
                if budget is None:
                    raise
                budget.note_truncated(stage)


@contextmanager
def locked(lock) -> Iterator[None]:
    """Bound audited lock acquisition without cancelling a foreign owner."""
    check = current_checkpoint()
    if check is None:
        with lock:
            yield
        return
    check()
    from . import foreground_priority

    with foreground_priority.awaiting_bulk():
        acquired = lock.acquire(timeout=check.remaining())
    if not acquired:
        raise ReadBudgetExhausted()
    try:
        check()
        yield
    finally:
        lock.release()
