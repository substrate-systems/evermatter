"""The synchronous save answer: one budget bounds an interactive covered save, and a busy store ends it with the input kept.

On a Cloud cell or while `EVERMATTER_SYNCHRONOUS_SAVE_ANSWER` is on, a covered save answers within the budget W from entry (applied, refused
or busy) instead of queueing. The call's one deadline bounds its contention wait, its place in the capture line, the
store's take of its request and the first take of the boundary. A request the store took is waited for up to the
ceiling C. A save that cannot commit by W answers busy: `COLLECTION_STORE_BUSY`, with nothing queued, so nothing can
apply later. This module holds the switch, the budget, the set of in-flight saves and the busy refusal; the seam in
`writer_lease` opens the budget, and each wait reads its deadline from here.
"""

from __future__ import annotations

import contextvars
import math
import os
import threading
import time
from collections.abc import Callable, Hashable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from typing import Any

from . import cloud_cell, mutation_lock
from .cli_ops import OpError

SWITCH = "EVERMATTER_SYNCHRONOUS_SAVE_ANSWER"
BUDGET_ENV = "EVERMATTER_SAVE_ANSWER_BUDGET_MS"
CEILING_ENV = "EVERMATTER_SAVE_ANSWER_CEILING_MS"
PER_LOGIN_ENV = "EVERMATTER_SAVE_ABSORB_PER_LOGIN"

BUSY_CODE = "COLLECTION_STORE_BUSY"
_DEFAULT_BUDGET_MS = 1000.0
_DEFAULT_CEILING_MS = 3000.0
_DEFAULT_PER_LOGIN = 2
#: The wait the busy refusal advises, in milliseconds: long enough that a resend meets a changed store.
RETRY_AFTER_BOUNDS_MS = (1000, 30000)

#: Refusals that prove nothing committed because the boundary or the store was busy. A closed set of the mutation
#: protocol's codes. `COLLECTION_STORE_BASIS_MOVED` is not here: a resend runs at once, so no wait helps.
_BUSY_SOURCES = frozenset({"MUTATION_BUSY", "MUTATION_WARMING", BUSY_CODE})  # nosemgrep: ep-word-set -- closed public error codes of the mutation protocol.


def is_busy_code(code: str) -> bool:
    """Whether a refusal says only that the boundary or the store was busy."""
    return code in _BUSY_SOURCES


def enabled() -> bool:
    """Cloud uses the answer budget. Personal installs opt in with the switch."""
    if cloud_cell.cloud_mode_enabled():
        return True
    return os.environ.get(SWITCH, "").strip().lower() in {"1", "true", "on", "yes"}  # nosemgrep: ep-word-membership -- the env switch's closed on spellings.


def _milliseconds(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        return default
    return value if math.isfinite(value) and value > 0 else default


def budget_seconds() -> float:
    """The answer budget W: how long an interactive covered save waits before it answers busy."""
    return _milliseconds(BUDGET_ENV, _DEFAULT_BUDGET_MS) / 1000


def ceiling_seconds() -> float:
    """The ceiling C: how long a call waits for a request the store took. Never below W."""
    return max(budget_seconds(), _milliseconds(CEILING_ENV, _DEFAULT_CEILING_MS) / 1000)


def absorb_per_login() -> int:
    """How many parked-writer slots one client login may hold."""
    try:
        value = int(os.environ.get(PER_LOGIN_ENV, _DEFAULT_PER_LOGIN))
    except ValueError:
        return _DEFAULT_PER_LOGIN
    return value if value > 0 else _DEFAULT_PER_LOGIN


@dataclass(eq=False)
class InFlight:
    """A covered save between its entry and its answer: what a check before a later save needs to know of it."""

    #: Whether it may change a declaration (`write_intake.may_change_declaration`); True when that was not decided.
    declares: bool
    #: The target it names (collection, row), as the operation entry's custody reads it; empty when unknown.
    row: tuple[Any, ...]
    #: Whether it may make a page appear (`Command.creates_no_page` unset); True when that was not decided.
    creates_page: bool = True
    #: The title and any `slug` that it gives the page it adds (`page_names.given_names`), where its command titles
    #: that page by its own `title` argument (`operation_entries.titles_the_page_it_creates`); None where it does
    #: not, or the save carries no title.
    named: tuple[str, ...] | None = None
    #: The collection titles that it may bring into being (`write_intake.collection_titles_given`); None where any.
    titles: frozenset[str] | None = None
    #: The title key and the manifest path of the collection that it creates (`note_create`); empty for any other save.
    creates: frozenset[str] = frozenset()
    #: Whether the queue applies it now, so that a later save can queue behind it.
    from_queue: bool = False


@dataclass(eq=False)
class Budget:
    """One call's deadlines on the monotonic clock. Shared by the threads that serve the call."""

    started: float
    wait_deadline: float
    ceiling_deadline: float
    #: The caller's login, whose share of parked-writer slots this call spends.
    login: Hashable | None
    #: Set once the call's write holds the boundary: it has started and runs to its end, so no later wait is capped.
    holding: bool = False
    #: Gives back the parked-writer slot the call took on entry, when the boundary was held then.
    _release_slot: Callable[[], None] | None = None
    _slot_lock: threading.Lock = field(default_factory=threading.Lock)

    def park(self, release: Callable[[], None]) -> None:
        """The call took a parked-writer slot before it waited for the boundary; `release` gives it back."""
        self._release_slot = release

    def holds_slot(self) -> bool:
        return self._release_slot is not None

    def end_wait(self) -> None:
        """The call no longer waits for the boundary: give back its slot, once."""
        with self._slot_lock:
            release, self._release_slot = self._release_slot, None
        if release is not None:
            release()


_BUDGET: contextvars.ContextVar[Budget | None] = contextvars.ContextVar("exomem_save_answer_budget", default=None)
#: This call's own entry among the saves in flight.
_ENTRY: contextvars.ContextVar[InFlight | None] = contextvars.ContextVar(
    "exomem_save_answer_entry", default=None,
)
_IN_FLIGHT_LOCK = threading.Lock()
_IN_FLIGHT: set[InFlight] = set()


def active() -> bool:
    """Whether this call runs under the answer budget, so it never queues."""
    return _BUDGET.get() is not None


def wait_deadline() -> float | None:
    """When this call stops waiting to start, or None outside the budget."""
    budget = _BUDGET.get()
    return None if budget is None else budget.wait_deadline


def ceiling_deadline() -> float | None:
    """When this call stops waiting for a request the store took, or None outside the budget."""
    budget = _BUDGET.get()
    return None if budget is None else budget.ceiling_deadline


def current_login() -> Hashable | None:
    budget = _BUDGET.get()
    return None if budget is None else budget.login


def acquire_seconds() -> float | None:
    """How long the call's first take of the boundary may wait; None when no budget caps it."""
    budget = _BUDGET.get()
    if budget is None or budget.holding:
        return None
    return max(0.0, budget.wait_deadline - time.monotonic())


def note_started() -> None:
    """The call's write holds the boundary: it runs to its end, whatever the budget says, and no longer waits."""
    budget = _BUDGET.get()
    if budget is not None:
        budget.holding = True
        budget.end_wait()


def holds_entry_slot() -> bool:
    """Whether this call took its parked-writer slot on entry, so its later wait in line takes no second one."""
    budget = _BUDGET.get()
    return budget is not None and budget.holds_slot()


def in_flight() -> tuple[InFlight, ...]:
    """The covered saves in this process that have entered and not yet answered."""
    with _IN_FLIGHT_LOCK:
        return tuple(_IN_FLIGHT)


def others_in_flight() -> tuple[InFlight, ...]:
    """The saves in flight other than this call's own."""
    own = _ENTRY.get()
    return tuple(entry for entry in in_flight() if entry is not own)


def note_create(manifest_path: str | None) -> None:
    """This call creates the collection of its title, or at this path, and first reads the vault's files for it."""
    own = _ENTRY.get()
    if own is not None:
        from . import write_intake

        own.creates = (own.titles or frozenset()) | ({manifest_path} if manifest_path else set())
        own.from_queue = write_intake.intake_replay_running()


def awaits_create(name: str, *, queued: bool = True) -> bool:
    """Whether this call is a covered save, and another one in flight in this process creates the collection `name`.

    `name` is a title's key or a manifest path. A create does not wait for another one of the same collection: its
    own turn decides. Without `queued`, a create that the queue applies does not count.
    """
    own = _ENTRY.get()
    return own is not None and name not in own.creates and any(
        name in entry.creates and (queued or not entry.from_queue) for entry in others_in_flight())


def entry_for(command: Any, leaf: Mapping[str, Any]) -> InFlight | None:
    """The in-flight entry of a call of `command` with the `leaf` arguments; None where it is no
    covered save. Reading the custody and the declaration fields costs no lookup outside the
    registry."""
    from . import operation_entries, page_names, write_intake
    from .commands import save_custody

    try:
        custody = save_custody(command, leaf)
        if custody is None:
            return None
        declares = write_intake.may_change_declaration(command, leaf)
        by_title = operation_entries.titles_the_page_it_creates(command.name)
        named = page_names.given_names(leaf.get("title"), leaf.get("slug")) if by_title else None
        return InFlight(
            declares, custody.target_values(leaf), not command.creates_no_page, named,
            write_intake.collection_titles_given(command, leaf) if declares else frozenset(),
        )
    except Exception:  # noqa: BLE001 - unreadable arguments may change anything
        return InFlight(True, ())


def listed_here() -> bool:
    """Whether this call runs inside a covered save listed as in flight, so it belongs to that
    save."""
    return _ENTRY.get() is not None


@contextmanager
def listed(entry: InFlight) -> Iterator[None]:
    """List one covered save as in flight until it answers, whatever the switch: a check before a
    later save reads the list (`others_in_flight`)."""
    own = _ENTRY.set(entry)
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT.add(entry)
    try:
        yield
    finally:
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT.discard(entry)
        _ENTRY.reset(own)


@contextmanager
def unbounded() -> Iterator[None]:
    """Run the calls inside as if no budget bound them. Only `write_intake.uncapped` uses it."""
    token = _BUDGET.set(None)
    try:
        yield
    finally:
        _BUDGET.reset(token)


@contextmanager
def answering(entry: InFlight, login: Hashable | None) -> Iterator[Budget]:
    """Bound one interactive covered save by the budget, and list it as in flight until it answers.

    A save that looked something up first is listed already, and keeps that one entry.
    """
    started = time.monotonic()
    budget = Budget(started, started + budget_seconds(), started + ceiling_seconds(), login)
    token = _BUDGET.set(budget)
    try:
        with nullcontext() if listed_here() else listed(entry):
            yield budget
    finally:
        budget.end_wait()
        _BUDGET.reset(token)


def hold_outlasts_budget(holder: Any) -> bool:
    """Whether the hold that `holder` describes is already older than W, so waiting for it cannot end inside the budget."""
    budget = _BUDGET.get()
    if budget is None or not isinstance(holder, dict) or holder.get("verified") is False:
        return False
    if holder.get("state", "held") != "held":
        return False
    age = holder.get("age_seconds")
    return isinstance(age, (int, float)) and not isinstance(age, bool) and age > budget.wait_deadline - budget.started


def busy_answer(error: BaseException) -> OpError | None:
    """The busy refusal that ends an interactive save the boundary or the store would not take in time.

    None for any other outcome: a committed one, one of unknown outcome, or a refusal of the save itself. The refusal
    states its wait as `retry_after_ms`, from the hold's age where `error` carries one, bounded to what a resend can
    use. `agent_refusal.reply` turns it into the agent's retry.
    """
    budget = _BUDGET.get()
    if budget is None or not isinstance(error, OpError):
        return None
    if error.code not in _BUSY_SOURCES or error.details.get("committed") is not False:
        return None
    advised = error.details.get("retry_after_ms")
    if not isinstance(advised, (int, float)) or isinstance(advised, bool) or not math.isfinite(advised):
        # A store refusal names no hold: advise by the age of the one this process sees, if any.
        advised = mutation_lock.dynamic_retry_after_ms(mutation_lock.active_mutation_snapshot())
    low, high = RETRY_AFTER_BOUNDS_MS
    details = {**error.details, "status": "retryable", "committed": False,
               "retry_after_ms": int(min(high, max(low, advised)))}
    answer = OpError(BUSY_CODE, error.message, error.remediation, details=details)
    # The reply leads with the busy sentence only for an answer the budget ended (`agent_refusal.reply`).
    answer.busy_answer = True  # type: ignore[attr-defined]
    # The intake reads it from the answer it keeps for (`write_intake_kept._keep_exit`).
    answer.nothing_to_keep = getattr(error, "nothing_to_keep", False)  # type: ignore[attr-defined]
    # A refusal that waited for nothing, such as one during warm-up, leaves the rest of W to the kept write.
    answer.answer_by = budget.wait_deadline  # type: ignore[attr-defined]
    return answer
