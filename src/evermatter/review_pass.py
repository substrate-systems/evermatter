"""The review queues' whole-vault passes, run in the background and held in process memory.

A review listing ranks the findings of two whole-vault passes: the review audit (`audit.audit`
over every category a review item can come from) and the activation scan (`activation.scan`).
On a large vault each pass takes tens of seconds, and every listing paid for them again, as did
every decision that names an item by id. The serving runtime's refresh worker runs each pass and
this module holds the result. Nothing is stored: a restart starts empty.

The held pass holds findings and their coverage only. Everything that decides what a caller sees
(release decisions, review state, ranking) runs on copies, in the caller's own request.

- Only the refresh worker runs a pass. A request never runs one: it reads the held pass, or it
  runs its own audit of its own categories, as before.
- A pass is held only for a caller from whom nothing can be withheld, and only such a caller
  reads it. Any other caller, a bound collection writer and a call with no principal bound keep
  the request path, so what they learn and what their request records do not change. A release
  verdict can depend on live state that no key names, so no pass is held for them.
- A held pass is current while the vault's change generation is the one the pass started at,
  the day is the day it ran, and it is younger than the maximum age.
- A read with no held pass keeps the request path and asks the worker for a pass.
- A read of a stale pass answers at once, and asks the worker for one refresh. The stale answer
  drops a finding whose page is gone and a due finding that the due-state projection no longer
  holds, and it names the pages that changed.
- When the last pass failed, nothing will replace a stale pass soon. A read of it then keeps the
  request path, until a pass succeeds.
- The worker runs a pass when a read asks for one. It also runs the first pass of the process
  once the vault has been quiet. Nothing else starts a pass: a pass that nobody reads is not
  renewed, and a failed pass is not tried again until a read asks.
- A pass runs every review category in one audit, so one failing check fails the pass. A failed
  pass replaces nothing. The gap before the next pass doubles with each failure in a row.
- The audit of a pass stops at the pass's limit, and a check may use all of that time. The checks that
  finished are held. An unfinished one keeps what the pass before it found, with that pass's age. One
  with nothing to keep is named: a read of such checks alone keeps the request path, and any other read
  answers without them and says so. A look-up that misses its item runs them itself before it calls the
  item missing. A pass that names a check is no failure, but it is never current: each read asks for the
  next one, which starts after the ordinary gap. A pass in which no check finished is abandoned, except
  one that gave its time to a stopped check first and still holds what the pass before it found.
- The pass after one with unfinished checks starts with them (`_order`). The activation scan is one walk
  with no such part to keep.
- A pass runs in the serving process beside requests, so it waits for a request in flight at the
  units of its work (`foreground_priority.bulk`). It only waits: the findings are those of a pass
  that no request met.
- A process with no refresh worker (a stdio server, the CLI, a standby) and a vault with no live
  change generation hold nothing.
- `status` says where the pass stands, for a lookup that no held pass answered: none yet, running,
  failed, abandoned at its limit, held in part, or not kept in this process, and when the worker may
  try next.
"""

from __future__ import annotations

import copy
import datetime as dt
import logging
import math
import os
import threading
import time
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from . import (
    audit_counts,
    call_spans,
    dreamer_delta,
    foreground_activity,
    foreground_priority,
    freshness,
    private_state,
    request_budget,
    state_paths,
)

if TYPE_CHECKING:
    from .audit import AuditFinding

log = logging.getLogger(__name__)

#: The two passes a review listing ranks.
AUDIT = "audit"
ACTIVATION = "activation"
_AUDIT_COUNTS = "audit_counts"

#: The freshness scope whose generation moves on every Markdown change in the vault.
_SCOPE = "vault"
#: Held passes per process: two for each vault it serves.
_HELD_CAP = 16
#: After a failed pass the gap is counted from at least this duration, so that a check that fails
#: at once is not tried again at once.
_FAILED_PASS_SECONDS = 1.0
#: The gap stops doubling after this many failures in a row.
_GAP_DOUBLINGS = 6
#: How far a review pass may run over its limit, as a share of it. The audit stops its checks at the limit; the rest
#: is for a check that sees that deadline late, and for reading the pages of what was found.
_AUDIT_OVERRUN = 0.25


def _setting(name: str, default: float) -> float:
    """A positive, finite number from the environment, or the default when unset or unusable."""
    try:
        value = float(os.environ.get(name) or default)
    except ValueError:
        return default
    # A timer refuses a longer wait than `threading.TIMEOUT_MAX`.
    return min(value, threading.TIMEOUT_MAX) if value > 0 and math.isfinite(value) else default


def quiet_seconds() -> float:
    """How long the vault has no foreground call before a background refresh may start."""
    return _setting("EVERMATTER_REVIEW_PASS_QUIET_SECONDS", 60.0)


def max_age_seconds() -> float:
    """The age after which a held pass is stale even when no page changed.

    Inputs other than Markdown pages (registries, governance, fixity state) do not move the change
    generation, so this bounds how long a pass can miss them.
    """
    return _setting("EVERMATTER_REVIEW_PASS_MAX_AGE_SECONDS", 1800.0)


def gap_factor() -> float:
    """The pause before a pass may start, as a multiple of the last pass's duration."""
    return _setting("EVERMATTER_REVIEW_PASS_GAP_FACTOR", 3.0)


def limit_seconds() -> float:
    """How long a background pass may run before it is abandoned, or before its audit stops its checks.

    A background pass yields to each foreground call, so under load it runs several times longer
    than a pass in a request.
    """
    return _setting("EVERMATTER_REVIEW_PASS_LIMIT_SECONDS", 1800.0)


@dataclass(frozen=True)
class _Pass:
    findings: tuple[AuditFinding, ...]
    coverage: Any
    generation: int
    day: dt.date
    as_of: str
    started: float
    #: Each finding page's live signature (`dreamer_delta`) when the pass started.
    pages: dict[str, str]
    #: `(category, path)` of each due finding that the due-state projection held after the pass.
    projected: frozenset[tuple[str, str]]
    #: The checks that have no findings here: time ended for them, and no pass before held any.
    unfinished: frozenset[str] = frozenset()


@dataclass(frozen=True)
class View:
    """Copies of one held pass's findings, for one request to filter, rank and annotate."""

    findings: list[AuditFinding]
    coverage: Any
    #: Vault-relative paths of finding pages that changed after the pass started.
    changed: frozenset[str]
    #: When the pass started, in UTC.
    as_of: str
    #: Whether a background refresh of this pass is due or running.
    refreshing: bool
    #: The checks that the caller asked for and the pass did not finish.
    unfinished: frozenset[str] = frozenset()
    #: Whether nothing since the pass can have changed what its finished checks found.
    fresh: bool = False


@dataclass
class _Worker:
    vault_root: Path
    stop: threading.Event = field(default_factory=threading.Event)
    wake: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    #: Keys that a read asked the worker to run, and the key it runs now.
    requested: set[tuple] = field(default_factory=set)
    running: tuple | None = None
    #: When the pass named by `running` started, in monotonic seconds.
    running_since: float | None = None
    cancel: threading.Event | None = None
    pending_counts: audit_counts.Measurement | None = None
    #: The checks that the last review audit had no time to start, and those that it stopped.
    not_started: frozenset[str] = frozenset()
    stopped: frozenset[str] = frozenset()

    def serving(self) -> bool:
        return self.thread is not None and self.thread.is_alive() and not self.stop.is_set()


#: How a pass that held nothing ended: it raised, or it ran past its limit.
FAILED = "failed"
ABANDONED = "abandoned"


class _Last(NamedTuple):
    """The last pass the worker tried for a key."""

    end: float
    duration: float
    #: Failures in a row, counting this pass.
    failures: int
    #: How this pass ended when it held nothing (`FAILED` or `ABANDONED`); unused after a success.
    outcome: str


_LOCK = threading.Lock()
# Only the worker and stop arbitrate a completed publication. Request locks protect memory only.
_COUNTS_PUBLICATION = threading.Lock()
_HELD: dict[tuple, _Pass] = {}
_LAST: dict[tuple, _Last] = {}
_WORKERS: dict[str, _Worker] = {}


def view(
    vault_root: Path, part: str, *, categories: Collection[str] | None = None
) -> View | None:
    """The findings of the held `part` pass for this caller, or None to keep the request path.

    `categories` keeps the findings of those categories only. This never runs a pass: with no
    pass held it asks the worker for one, and the request runs its own audit as before. So it does
    when the held pass finished none of `categories`.
    """
    if not _unrestricted(vault_root):
        return None
    generation = _generation(vault_root)
    if generation is None:
        return None
    key = (_canonical(vault_root), part)
    with _LOCK:
        held = _HELD.get(key)
        worker = _WORKERS.get(key[0])
        last = _LAST.get(key)
    if worker is None or not worker.serving():
        # Nothing keeps a pass current in this process.
        return None
    if held is None:
        _ask(worker, key)
        return None
    if not _current(held, generation):
        _ask(worker, key)
        if last is not None and last.failures and not _fresh(held, generation):
            # The last pass failed, so this one would stay stale: answer as before.
            return None
    wanted = None if categories is None else frozenset(categories)
    if wanted and wanted <= held.unfinished:
        return None
    return _view(vault_root, key, held, wanted, generation)


#: Where a pass stands (`Status.state`). `FAILED` and `ABANDONED` are also how a pass ended.
HELD = "held"
STALE = "stale"
#: The held pass has checks that it did not finish.
PARTIAL = "partial"
NONE_YET = "none"
RUNNING = "running"
#: This process keeps no pass for the vault: no worker serves it, or the vault has no change generation.
UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Status:
    """Where the review pass stands, for a lookup that no held pass answered."""

    state: str
    #: Whether a held pass can serve the bound caller at all. A restricted caller never reads one.
    serves_caller: bool
    #: Seconds until the worker may start the next pass when a read asks; 0 when it may now. None
    #: when no pass is coming: one is running, or this process keeps none.
    next_pass_in: float | None
    #: Seconds the running pass has run, when one runs.
    running_for: float | None
    #: Seconds after which the worker abandons a pass, or its audit stops its checks.
    limit: float


def status(vault_root: Path) -> Status:
    """Where the pass that a review lookup waits on stands: the first of the two that is not current.

    This reads the worker's own record and never runs or asks for a pass.
    """
    generation = _generation(vault_root)
    serves = _unrestricted(vault_root)
    now = time.monotonic()
    found: Status | None = None
    for part in (AUDIT, ACTIVATION):
        found = _part_status(vault_root, (_canonical(vault_root), part), generation, serves, now)
        if found.state != HELD:
            break
    assert found is not None
    return found


def request_audit_counts(vault_root: Path, vault: str) -> dict:
    """Read counts after the audit command's owner admission and request a pass when due."""
    history = audit_counts.read(vault_root, vault)
    latest = history.latest_attempt
    key = (_canonical(vault_root), _AUDIT_COUNTS)
    with request_budget.locked(_LOCK):
        worker = _WORKERS.get(key[0])
        last = _LAST.get(key)
        if worker is None or not worker.serving():
            state = UNAVAILABLE
        elif worker.running == key:
            state = ABANDONED if worker.cancel is not None and worker.cancel.is_set() else RUNNING
        elif _counts_current(history):
            state = "completed" if latest is not None and latest.every_check_ran else "partial"
        else:
            # A request during backoff asks for one retry. Subsequent requests coalesce.
            if key not in worker.requested:
                worker.requested.add(key)
                worker.wake.set()
            state = "queued" if last is None or not last.failures else last.outcome
    return {"status": state, **history.as_dict()}


def offer_audit_counts(vault_root: Path, measurement: audit_counts.Measurement) -> None:
    """Give the worker a full, released foreground measurement with no file I/O."""
    canonical = _canonical(vault_root)
    with _LOCK:
        worker = _WORKERS.get(canonical)
        if worker is None or not worker.serving():
            return
        pending = worker.pending_counts
        if pending is None or pending.started_at < measurement.started_at:
            worker.pending_counts = measurement
            worker.wake.set()


def _counts_current(history: audit_counts.History) -> bool:
    latest = history.latest_attempt
    return latest is not None and (
        dt.datetime.now(dt.UTC) - latest.finished_at
    ).total_seconds() < max_age_seconds()


def _part_status(
    vault_root: Path, key: tuple, generation: int | None, serves: bool, now: float
) -> Status:
    with _LOCK:
        held, last = _HELD.get(key), _LAST.get(key)
        worker = _WORKERS.get(key[0])
        running = worker is not None and worker.running == key
        started = worker.running_since if worker is not None else None
    limit = limit_seconds()
    if generation is None or worker is None or not worker.serving():
        return Status(UNAVAILABLE, serves, None, None, limit)
    if running and started is not None:
        return Status(RUNNING, serves, None, now - started, limit)
    wait = 0.0 if last is None else max(0.0, _next_attempt(last) - now)
    if last is not None and last.failures:
        state = last.outcome
    elif held is not None:
        state = HELD if _current(held, generation) else PARTIAL if held.unfinished else STALE
    else:
        state = NONE_YET
    return Status(state, serves, wait, None, limit)


def _generation(vault_root: Path) -> int | None:
    """The change key a pass is held against: the store revision in store mode, file freshness otherwise."""
    from .vault_store import mode, read

    if mode.store_mode_for_reads(vault_root):
        return read.current_revision(vault_root)
    return freshness.generation(vault_root, _SCOPE)


def _unrestricted(vault_root: Path) -> bool:
    """Whether nothing can be withheld from the bound caller: the one caller a pass is held for.

    The audit parses every page for this caller, and for no other. An unbound call is not this
    caller: the release plane gives it no filter, and the audit still withholds from it.
    """
    from .governance import egress
    from .governance import principal as principal_module

    return (
        principal_module.current_principal() is not None
        and not egress.caller_restricted(Path(vault_root))
    )


def _canonical(vault_root: Path) -> str:
    return str(Path(vault_root).resolve(strict=False))


def _current(held: _Pass, generation: int) -> bool:
    return not held.unfinished and _fresh(held, generation)


def _fresh(held: _Pass, generation: int) -> bool:
    """Whether nothing since the pass can have changed what its finished checks found."""
    return (
        held.generation == generation
        and held.day == dt.datetime.now(dt.UTC).date()
        and time.monotonic() - held.started < max_age_seconds()
    )


def _order(worker: _Worker | None, checks: frozenset[str]) -> list[frozenset[str]]:
    """The audits of one pass, in turn: all checks in one, or first those that the last pass did not finish.

    A check that was stopped goes last, with all the time that the others leave. When it was already the
    last and time still ended, it goes first and has the whole pass.
    """
    behind = worker.not_started if worker is not None else frozenset()
    slow = worker.stopped if worker is not None else frozenset()
    turns = [behind, checks - behind - slow, slow] if behind else [slow, checks - slow]
    return [turn for turn in turns if turn]


def _run_audits(vault_root: Path, key: tuple, now: dt.datetime) -> dict[str, Any]:
    """The fields of a review pass: what its audits found within the limit, and what the held pass keeps for the rest."""
    from . import attention, audit

    checks = frozenset(attention._TRIAGEABLE_CATEGORIES)
    with _LOCK:
        worker, held = _WORKERS.get(key[0]), _HELD.get(key)
    # The audit holds the delivery reserve back from its budget.
    budget = request_budget.RequestBudget(seconds=limit_seconds() + request_budget.DELIVERY_RESERVE_SECONDS)
    turns = _order(worker, checks)
    # A pass that starts with a stopped check can end in it, and the next pass then starts with the others.
    retries = worker is not None and turns[0] == worker.stopped
    reports = [
        audit.audit(
            vault_root, categories=sorted(turn), today=now.date(), now=now, budget=budget,
            collect_counts=False,  # a pass that nothing cut reads like an audit without a budget
            share_time=False,
        )
        for turn in turns
    ]
    findings = [finding for report in reports for finding in report.findings]
    coverage = {k: v for report in reports for k, v in ((report.metadata or {}).get("coverage") or {}).items()}
    stopped = frozenset().union(*(report.interrupted for report in reports))
    not_started = frozenset().union(*(report.skipped for report in reports))
    unfinished = stopped | not_started
    if worker is not None:
        worker.not_started, worker.stopped = not_started, stopped
    if unfinished:
        log.warning(
            "review pass ended at its limit; %d of %d checks did not finish: %s",
            len(unfinished), len(checks), ", ".join(sorted(unfinished)),
        )
    kept = unfinished - held.unfinished if held is not None else frozenset()
    if unfinished == checks and not (kept and retries):
        raise request_budget.ReadBudgetExhausted()
    fields: dict[str, Any] = {"unfinished": unfinished - kept}
    if held is not None and kept:
        earlier, _changed = _still_true(vault_root, held, [f for f in held.findings if f.category in kept])
        findings += earlier
        coverage = {k: v for k, v in coverage.items() if k not in kept} | {
            k: v for k, v in (held.coverage or {}).items() if k in kept
        }
        fields |= {"generation": held.generation, "day": held.day, "as_of": held.as_of, "started": held.started}
        fields["pages"] = {rel: held.pages[rel] for f in earlier for rel in (f.path, *(f.paths or ())) if rel in held.pages}
    return {**fields, "findings": findings, "coverage": coverage or None}


def _compute(vault_root: Path, key: tuple, generation: int) -> _Pass:
    """Run one pass under the worker's principal, and record what a stale read compares with it."""
    part = key[1]
    started = time.monotonic()
    now = dt.datetime.now(dt.UTC)
    live = dreamer_delta.all_signatures(vault_root) or {}
    fields: dict[str, Any] = {"part": part}
    # The span's time counts the waits for requests; `waited_ms` lets a later comparison take them apart.
    with call_spans.span("review_pass.compute", fields), foreground_priority.recording_waits(fields):
        if part == AUDIT:
            found = _run_audits(vault_root, key, now)
        else:
            from . import activation

            scan = activation.scan(vault_root)
            found = {"findings": scan.findings, "coverage": scan.coverage}
    findings = found["findings"]
    pages = {
        rel: live[rel]
        for finding in findings
        for rel in (finding.path, *(finding.paths or ()))
        if rel in live
    }
    return _Pass(**{
        "generation": generation,
        "day": now.date(),
        "as_of": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
        "started": started,
        **found,
        "findings": tuple(findings),
        "pages": {**pages, **found.get("pages", {})},
        "projected": _projected(vault_root, findings),
    })


def _projected(vault_root: Path, findings: list[AuditFinding]) -> frozenset[tuple[str, str]]:
    """`(category, path)` of each due finding that the due-state projection holds now."""
    from . import due_state

    due = {(f.category, f.path) for f in findings if f.category in due_state.PROJECTION_CATEGORIES}
    return (due_state.projected(vault_root, due) if due else None) or frozenset()


def _hold(key: tuple, fresh: _Pass) -> None:
    with _LOCK:
        held = _HELD.get(key)
        if held is not None and held.started > fresh.started:
            return
        _HELD.pop(key, None)
        while len(_HELD) >= _HELD_CAP:
            _HELD.pop(next(iter(_HELD)))
        _HELD[key] = fresh


def _view(
    vault_root: Path,
    key: tuple,
    held: _Pass,
    wanted: frozenset[str] | None,
    generation: int | None,
) -> View:
    findings = [f for f in held.findings if wanted is None or f.category in wanted]
    changed: set[str] = set()
    if generation != held.generation:
        findings, changed = _still_true(vault_root, held, findings)
    with _LOCK:
        worker = _WORKERS.get(key[0])
        refreshing = worker is not None and (key in worker.requested or worker.running == key)
    return View(
        # Ranking shares a finding's meta with the reason it builds, and review state annotates
        # reasons in place, so each request ranks its own copies.
        findings=[copy.deepcopy(f) for f in findings],
        coverage=copy.deepcopy(held.coverage),
        changed=frozenset(changed),
        as_of=held.as_of,
        refreshing=refreshing,
        unfinished=held.unfinished if wanted is None else held.unfinished & wanted,
        fresh=generation is not None and _fresh(held, generation),
    )


def _still_true(
    vault_root: Path, held: _Pass, findings: list[AuditFinding]
) -> tuple[list[AuditFinding], set[str]]:
    """The findings a stale pass may still answer with, and the pages that changed since it.

    A page the pass saw and the vault no longer holds was moved or deleted. A due finding that
    the projection held after the pass and holds no longer was resolved by a write; a due finding
    the projection did not hold then is kept, because the projection lags edits made outside the
    service. A projection that cannot be read resolves nothing.
    """
    from . import due_state

    rels = sorted({
        rel for f in findings for rel in (f.path, *(f.paths or ())) if rel in held.pages
    })
    now = dreamer_delta.page_states(vault_root, rels)
    if now is None:
        # The change map stopped being live, so nothing here can judge a page.
        return findings, set()
    gone = {rel for rel in rels if rel not in now}
    changed = {rel for rel in rels if rel in now and now[rel].sig != held.pages[rel]}
    watched = {(f.category, f.path) for f in findings} & held.projected
    # One read of the projection for the listing. None: it cannot be read, so it resolves nothing.
    still = due_state.projected(vault_root, watched) if watched else None
    kept = [
        f
        for f in findings
        if not any(rel in gone for rel in (f.path, *(f.paths or ())))
        and (still is None or (f.category, f.path) not in watched or (f.category, f.path) in still)
    ]
    return kept, changed


# --- the background refresh -------------------------------------------------------------------


def start(vault_root: Path) -> threading.Thread | None:
    """Keep this vault's held passes current in the background. Idempotent."""
    canonical = _canonical(vault_root)
    with _LOCK:
        worker = _WORKERS.get(canonical)
        if worker is not None and worker.serving():
            return worker.thread
        worker = _Worker(Path(vault_root))
        worker.thread = threading.Thread(
            target=_run, args=(worker,), name="exomem-review-pass", daemon=True
        )
        _WORKERS[canonical] = worker
    worker.thread.start()
    return worker.thread


def stop(timeout: float = 2.0, *, worker: threading.Thread | None = None) -> None:
    """Stop the refresh worker that runs `worker`, or every one; a pass in flight is abandoned."""
    with _COUNTS_PUBLICATION, _LOCK:
        stopping = [
            (canonical, item) for canonical, item in _WORKERS.items()
            if worker is None or item.thread is worker
        ]
        for canonical, item in stopping:
            _WORKERS.pop(canonical, None)
            for part in (AUDIT, ACTIVATION):
                _HELD.pop((canonical, part), None)
            _LAST.pop((canonical, _AUDIT_COUNTS), None)
            item.stop.set()
            item.wake.set()
            if item.cancel is not None:
                item.cancel.set()
    for _, item in stopping:
        if item.thread is not None and item.thread is not threading.current_thread():
            item.thread.join(timeout=timeout)


def _ask(worker: _Worker, key: tuple) -> None:
    with _LOCK:
        worker.requested.add(key)
    worker.wake.set()


def _run(worker: _Worker) -> None:
    canonical = _canonical(worker.vault_root)
    while not worker.stop.is_set():
        worker.wake.wait(min(5.0, quiet_seconds()))
        worker.wake.clear()
        for part in (AUDIT, ACTIVATION, _AUDIT_COUNTS):
            if worker.stop.is_set():
                return
            key = (canonical, part)
            if part == _AUDIT_COUNTS:
                _publish_offered_counts(worker)
            if _due(worker, key):
                _refresh(worker, key)


def _due(worker: _Worker, key: tuple) -> bool:
    """Whether the worker should run this pass now.

    A read asked for it, or the worker has not tried this pass yet and the vault has been quiet.
    Nothing else starts a pass. The last pass ended at least the gap ago, and the gap doubles
    with each failure in a row.
    """
    if key[1] == _AUDIT_COUNTS:
        with _LOCK:
            last = _LAST.get(key)
            if key not in worker.requested or (last is not None and time.monotonic() < _next_attempt(last)):
                return False
        # A pass or foreground offer can have finished since a request asked.
        if _counts_current(audit_counts.read(worker.vault_root, audit_counts.vault_binding(worker.vault_root))):
            with _LOCK:
                worker.requested.discard(key)
            return False
        return True

    generation = _generation(worker.vault_root)
    if generation is None:
        return False
    with _LOCK:
        held = _HELD.get(key)
        last = _LAST.get(key)
        if held is not None and _current(held, generation):
            # Reads that asked while the last pass ran are answered by it.
            worker.requested.discard(key)
            return False
        asked = key in worker.requested
    if last is None:
        return asked or foreground_activity.idle_seconds(worker.vault_root) >= quiet_seconds()
    return asked and time.monotonic() >= _next_attempt(last)


def _next_attempt(last: _Last) -> float:
    """The monotonic time from which the worker may try this pass again once a read asks.

    The last pass ended at least the gap ago, and the gap doubles with each failure in a row.
    """
    duration = last.duration
    if last.failures:
        duration = max(duration, _FAILED_PASS_SECONDS) * 2 ** min(last.failures, _GAP_DOUBLINGS)
    return last.end + gap_factor() * duration


def _publish_counts(
    worker: _Worker, measurement: audit_counts.Measurement,
    *, cancel: threading.Event | None = None, deadline: float | None = None,
) -> bool:
    vault = measurement.vault
    if vault != audit_counts.vault_binding(worker.vault_root):
        return False
    history = audit_counts.read(worker.vault_root, vault)
    updated = history.with_measurement(measurement)
    if updated == history:
        return True
    directory = state_paths.ensure_vault_state_dir(worker.vault_root)
    with private_state.stage_record(
        directory, audit_counts.STEM, audit_counts.record(vault, updated),
        temp_suffix=".tmp", durable=True,
    ) as staged:
        with _COUNTS_PUBLICATION:
            if (worker.stop.is_set() or vault != audit_counts.vault_binding(worker.vault_root)
                    or (cancel is not None and cancel.is_set())
                    or (deadline is not None and time.monotonic() >= deadline)):
                return False
            os.replace(staged, directory / audit_counts.FILENAME)
    return True


def _publish_offered_counts(worker: _Worker) -> None:
    with _LOCK:
        measurement = worker.pending_counts
        worker.pending_counts = None
    if measurement is not None:
        try:
            _publish_counts(worker, measurement)
        except (OSError, ValueError):
            log.warning("could not retain foreground audit counts", exc_info=True)


def _compute_counts(vault_root: Path) -> audit_counts.Measurement | None:
    from . import audit
    from .governance import egress, policy

    if egress.owner_only_aggregate(vault_root) is not None:
        return None
    vault = audit_counts.vault_binding(vault_root)
    if vault is None:
        return None
    started = dt.datetime.now(dt.UTC)
    report = audit.audit(
        vault_root, today=started.date(), now=started, source_context=False,
        collect_counts=True, enrich_sensing=False,
    )
    foreground_priority.yield_in_bulk()
    with policy.outside_request_policy_snapshot(), state_paths.outside_resolution_scope():
        if egress.owner_only_aggregate(vault_root) is not None:
            return None
    return audit_counts.Measurement.from_report(vault, started, report)


def _refresh(worker: _Worker, key: tuple) -> None:
    """Run one pass at background priority; hold it only when it finished in time."""
    from .governance import principal as principal_module

    # A `StopEvent`, so the limit or a stop ends a pass that waits at a yield now, not at the wait's cap.
    cancel = foreground_priority.StopEvent()
    limit = limit_seconds()
    ends = min(limit * (1 + _AUDIT_OVERRUN), threading.TIMEOUT_MAX) if key[1] == AUDIT else limit
    timer = threading.Timer(ends, cancel.set)
    timer.daemon = True
    started = time.monotonic()
    with _LOCK:
        if _WORKERS.get(key[0]) is not worker or worker.stop.is_set():
            return
        worker.requested.discard(key)
        worker.running = key
        worker.running_since = started
        worker.cancel = cancel
    fresh: _Pass | None = None
    retained_counts = False
    outcome = FAILED
    try:
        with (
            principal_module.library_scope(),
            foreground_activity.background_scope(worker.vault_root),
            foreground_priority.bulk(stop=cancel),
        ):
            # A pass that starts beside a request waits for it first. The audit and the scan wait for
            # requests at their own units; this wait keeps the pass from reading anything before then.
            foreground_priority.yield_in_bulk()
            if key[1] == _AUDIT_COUNTS:
                # The foreground request that held this yield may have finished the whole audit.
                _publish_offered_counts(worker)
                retained_counts = _counts_current(
                    audit_counts.read(worker.vault_root, audit_counts.vault_binding(worker.vault_root)),
                )
                if not retained_counts:
                    deadline = time.monotonic() + limit
                    timer.start()
                    measurement = _compute_counts(worker.vault_root)
                    if measurement is not None:
                        retained_counts = _publish_counts(worker, measurement, cancel=cancel, deadline=deadline)
            else:
                generation = _generation(worker.vault_root)
                # The worker's own caller must be the caller that a pass is held for.
                if generation is not None and _unrestricted(worker.vault_root):
                    timer.start()
                    fresh = _compute(worker.vault_root, key, generation)
        if cancel.is_set():
            log.warning("review pass took longer than %.0f s; abandoned", limit_seconds())
            fresh, outcome = None, ABANDONED
    except (foreground_priority.BulkCancelled, request_budget.ReadBudgetExhausted):
        # The limit, a stop, or an audit deadline that came before any check finished.
        outcome = ABANDONED
        if worker.stop.is_set():
            log.info("review pass abandoned")
        else:
            log.warning("review pass ran out of time (limit %.0f s); abandoned", limit_seconds())
    except Exception:  # noqa: BLE001 - a failed pass keeps the held one; a read asks for the next
        log.warning("review pass failed; the held pass stays", exc_info=True)
    finally:
        timer.cancel()
        with _LOCK:
            previous = _LAST.get(key)
            if _WORKERS.get(key[0]) is worker:
                failures = 0 if fresh is not None or retained_counts else (previous.failures if previous else 0) + 1
                _LAST[key] = _Last(time.monotonic(), time.monotonic() - started, failures, outcome)
            worker.running = None
            worker.running_since = None
            worker.cancel = None
    if fresh is not None:
        _hold(key, fresh)
