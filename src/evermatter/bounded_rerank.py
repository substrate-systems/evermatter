"""A budgeted rerank: whether it may run, and scoring that stops when its caller stops waiting.

Both search paths, the ordinary `find` and the governed projection, ask this module before and while they
rerank under a request budget. A call without a budget never comes here: it scores and loads the model
directly, as before.

What this prevents is a search that answers after its client has gone, because a cold model load or a slow
scoring batch ran inside it. What it costs when it fires wrongly is one answer in the fused order, which says
so: a budget block, a `warming` component or a `degraded` marker, never a silent omission.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from . import request_budget

log = logging.getLogger(__name__)

#: The name a search's budget uses for the rerank stage.
STAGE = "rerank"
#: The largest rerank candidate prefix a caller may ask for.
MAX_CANDIDATES = 300
#: Pairs per scoring batch. The worker reads its abandon flag between batches, so a caller that stopped
#: waiting costs at most one more batch, and each batch takes the model gate on its own.
BATCH_PAIRS = 8
#: How long a failed background load stands before a budgeted call may start another one.
LOAD_RETRY_SECONDS = 60.0
LOAD_THREAD = "reranker-load"
SCORER_THREAD = "rerank-scorer"

#: How a caller reports a rerank that did not run: on the budget (already recorded here), as a warming
#: component, or as a degraded lane. Each keeps the result out of the cache.
Marker = Literal["budget", "warming", "degraded"]


@dataclass(frozen=True, slots=True)
class NotRun:
    """A due rerank that kept the fused order: its outcome for timing-enabled responses, and its marker."""

    outcome: dict[str, Any]
    marker: Marker


def candidate_limit(limit: int, requested: int | None = None, *, beyond: int = 0) -> int:
    """How many leading fused candidates a rerank scores for a page of `limit` hits.

    `beyond` counts the results of that page that the first `3 * limit` places lack (`picture_words`).
    """
    return min(3 * limit + beyond, requested or MAX_CANDIDATES)


class _Slot:
    """The one process-wide scoring slot, and how long its holder has had it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held_since: float | None = None
        # What a caller saw when it gave up waiting, per thread: the busy outcome reports it.
        self._observed = threading.local()

    def acquire(self, *, timeout: float) -> bool:
        if self._lock.acquire(timeout=max(0.0, timeout)):
            self._held_since = time.monotonic()
            return True
        since = self._held_since
        self._observed.held = None if since is None else time.monotonic() - since
        return False

    def release(self) -> None:
        self._held_since = None
        self._lock.release()

    def held_when_refused(self) -> float | None:
        """Seconds the holder had held the slot when this thread's last wait for it ran out; None if unknown."""
        return getattr(self._observed, "held", None)


_SLOT = _Slot()
_LOAD_LOCK = threading.Lock()
_loader: threading.Thread | None = None
#: The last background load's failure: when it happened, the outcome reason and the error class.
_failure: tuple[float, str, str] | None = None


def _resident() -> bool:
    # The same fact `model_reaper.default_slots()` reads, not a second bookkeeping.
    from . import embeddings

    return getattr(embeddings, "_RERANKER", None) is not None


def _failure_reason(error: BaseException) -> str:
    return "dependency_unavailable" if isinstance(error, ImportError) else "runtime_failure"


def _load() -> None:
    global _failure
    from . import embeddings, runtime_resources

    try:
        embeddings.get_reranker()
    except runtime_resources.ModelBusyError:
        # The model gate was full, so the load never started: nothing failed, and the next budgeted call
        # may start another load.
        log.info("background reranker load deferred: model compute is busy")
        return
    except Exception as error:  # noqa: BLE001 - a failed load is recorded and reported, never raised
        log.warning("background reranker load failed: %s: %s", type(error).__name__, error)
        with _LOAD_LOCK:
            _failure = (time.monotonic(), _failure_reason(error), type(error).__name__)
        return
    with _LOAD_LOCK:
        _failure = None


def _recent_failure() -> tuple[float, str, str] | None:
    with _LOAD_LOCK:
        failure = _failure
    if failure is None or time.monotonic() - failure[0] >= LOAD_RETRY_SECONDS:
        return None
    return failure


def _start_load() -> None:
    """Start the one background load, unless one is already running."""
    global _loader
    with _LOAD_LOCK:
        if _loader is not None and _loader.is_alive():
            return
        _loader = threading.Thread(target=_load, name=LOAD_THREAD, daemon=True)
        _loader.start()


def admit(budget: request_budget.RequestBudget) -> NotRun | None:
    """None when a budgeted rerank may score now; otherwise why it keeps the fused order.

    A rerank is admitted only when the time left covers the rerank and delivery reserves; a refusal is
    recorded on the budget. A cold model is never loaded inside the request: the call starts one background
    load and defers. A load that failed less than `LOAD_RETRY_SECONDS` ago is reported instead of retried.
    """
    if not budget.can_afford(request_budget.RERANK_RESERVE_SECONDS + request_budget.DELIVERY_RESERVE_SECONDS):
        budget.note_skipped(STAGE)
        return NotRun({"decision": "skipped", "reason": "request_budget"}, "budget")
    if not _resident():
        failure = _recent_failure()
        if failure is not None:
            return NotRun({"decision": "unavailable", "reason": failure[1]}, "degraded")
        _start_load()
        return NotRun({"decision": "deferred", "reason": "model_loading"}, "warming")
    return None


def score(budget: request_budget.RequestBudget, query: str, passages: Sequence[str]) -> list[Any]:
    """Raw scores for `passages`, in order, or `request_budget.BlockingCallTimeout` when the wait ran out.

    The worker gets only the query and detached passage strings, never the request's context or a store
    handle. Validation and ordering stay with the caller; scores that arrive after the wait are dropped.
    """
    detached_query = str(query)
    detached = tuple(str(passage) for passage in passages)
    abandoned = threading.Event()

    def run() -> list[Any]:
        from . import embeddings

        scores: list[Any] = []
        for start in range(0, len(detached), BATCH_PAIRS):
            if abandoned.is_set():
                break  # Nobody reads this result any more: the caller left when it set the flag.
            scores.extend(embeddings.rerank_pairs(detached_query, list(detached[start:start + BATCH_PAIRS])))
        return scores

    delivery = request_budget.DELIVERY_RESERVE_SECONDS
    try:
        return request_budget.bounded_blocking_call(
            run,
            remaining=lambda: budget.remaining() - delivery,
            slots=_SLOT,
            slot_seconds=budget.remaining() - request_budget.RERANK_RESERVE_SECONDS - delivery,
            thread_name=SCORER_THREAD,
        )
    except request_budget.BlockingCallTimeout:
        abandoned.set()
        raise


def not_run(timeout: request_budget.BlockingCallTimeout, budget: request_budget.RequestBudget | None) -> NotRun:
    """The outcome of a scoring wait that ran out, recorded on the budget when the budget caused it."""
    if timeout.phase == "slot":
        # Neither the budget nor warming: another search holds the scorer.
        held = _SLOT.held_when_refused()
        return NotRun(
            {
                "decision": "skipped",
                "reason": "reranker_busy",
                "slot_held_seconds": None if held is None else round(held, 3),
            },
            "degraded",
        )
    if timeout.phase == "work":
        if budget is not None:
            budget.note_truncated(STAGE)
        return NotRun({"decision": "truncated", "reason": "request_budget"}, "budget")
    if budget is not None:
        budget.note_skipped(STAGE)
    return NotRun({"decision": "skipped", "reason": "request_budget"}, "budget")


def failed(error: BaseException) -> dict[str, Any]:
    """The outcome of a scorer that raised: the rerank did not run, and the response is degraded."""
    reason = _failure_reason(error)
    return {"decision": "unavailable" if reason == "dependency_unavailable" else "failed", "reason": reason}
