"""Governed maintenance jobs: a remote maintenance write that outlives its request.

A remote ``backfill-ids``, ``fix`` or ``reconcile`` write is admitted by
``writer_lease.invoke_command`` with a ``plan_id`` and a ``why``. The request
thread claims one job row, starts a daemon thread and returns a handle at once.
The thread dispatches the real leaf through ``invoke_command`` as the starting
principal on the internal ``maintenance-job`` surface, so every ordinary check
still applies. The leaf holds the mutation boundary only in short holds of its
own (``in_hold``): ``commit_pages`` holds it per chunk of pages, and
``reconcile`` per phase. In a store-mode vault the leaf stays on the job's
thread and each hold visits the store thread as one request, so the job never
keeps that thread from other requests. It reports through ``checkpoint``,
``note`` and ``record_paths``. A request thread never holds the boundary for a
job's work.

State lives in ``.maintenance-jobs.sqlite`` in the vault's state directory. A
job belongs to the process that runs it (the idempotency owner identity). A row
whose owner is gone reads as ``interrupted``; the next claim and the service
activation record it.

The receipt of a finished job is bounded however large the vault is: a status
read returns the totals, the chunk count, the leaf's small notes and a reduced
leaf report. The paths, with the IDs a job minted, are read page by page
(``job_status`` with a ``cursor``), each page at most half of the 64 KiB response bound.

A preview of one of these modes outlasts a request on a large vault, so the owner's remote preview runs
as a read-only job too: same row, same thread, no mutation boundary. Its receipt holds the preview
report with its ``plan_id`` and lists the planned pages as entries.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from . import (
    access,
    foreground_priority,
    request_budget,
    reserved_paths,
    sidecar_store,
    state_paths,
)
from .cli_ops import OpError

#: A job's state is one of these; a job is terminal once it leaves ``RUNNING``.
RUNNING = "running"
COMPLETED = "completed"
FAILED = "failed"
CANCELLED = "cancelled"
INTERRUPTED = "interrupted"

#: The internal surface a job's dispatch runs on. It is not request-bound, so the
#: remote admission gate in ``invoke_command`` does not run a second time.
SURFACE = "maintenance-job"

#: Stop codes a checkpoint raises, and the error code a swept row carries.
CANCEL_CODE = "CANCELLED"
SHUTDOWN_CODE = "SERVICE_STOPPING"
MEMORY_PRESSURE_CODE = "MEMORY_PRESSURE"
OWNER_GONE_CODE = "OWNER_GONE"

# Closed maintain_memory mode literals: protocol names, not a vocabulary a vault defines.
#: Job kinds, each with the arguments its plan binds as flags. A request-bound surface admits a write
#: of one of these modes only as a job, and only with the plan_id of its preview and a why.
JOB_FLAGS: dict[str, tuple[str, ...]] = {  # nosemgrep: ep-word-set -- closed maintain_memory mode and argument literals
    "backfill-ids": (),
    "capture-metadata": ("recover", "originals_root"),
    "collections-store": ("acknowledge_skipped", "collection"),
    "convert-originals": (),
    "fix": ("rebuild_embeddings",),
    "markdown-originals": (),
    "path-variants": (),
    "reconcile": ("rebuild_graph",),
    "rewrite-identity": (),
    "rollback-identity": (),
}
JOB_MODES = frozenset(JOB_FLAGS)
#: Job kinds whose owner preview runs as a job too. The collections-store preview keeps its synchronous
#: answer: the preflight it runs is bounded by its own deadline (`preflight.DEADLINE_SECONDS`).
PREVIEW_JOB_MODES = JOB_MODES - {"collections-store"}  # nosemgrep: ep-word-set -- one closed mode literal
#: Marks a preview in a row's flags. It is a flag, not a column, because the dedupe key already includes
#: the flags (an identical running preview joins, a write never does) and the store needs no migration.
_PREVIEW_FLAG = "preview"
# Keep the issuing cell with an operator job, including when its store is restored elsewhere.
_OPERATOR_CELL = "operator_cell"
_OPERATOR_TOTALS = "operator_write_totals"
_OPERATOR_SUMMARY = "identity_rewrite_counts"
MODE_STATUS = "maintenance-job"
MODE_CANCEL = "maintenance-job-cancel"
# Internal job mode. Access is bound to the Source preview admission proof.
_SOURCE_PREVIEW = "source-preview"
# Closed read-only Source preview error codes that may cross the job boundary.
_SOURCE_PREVIEW_PUBLIC_ERRORS = frozenset({
    "RECLASSIFICATION_PREVIEW_WARMING", "RECLASSIFICATION_PREVIEW_UNAVAILABLE",
})
_SOURCE_PREVIEW_FAILED = "RECLASSIFICATION_PREVIEW_FAILED"
_SOURCE_PREVIEW_DEADLINE = "PREVIEW_DEADLINE"
_SOURCE_PREVIEW_SECONDS = 600.0
# Leave time within the job budget to record a terminal after rolling back a report.
_SOURCE_PREVIEW_TERMINAL_SECONDS = 1.0
# A poll can briefly hold the WAL open while the worker switches to its publication connection.
_SOURCE_PREVIEW_SQLITE_WAIT_SECONDS = 0.25
_SOURCE_PREVIEW_PAGE_ROWS = 128
_ENTRY_INSERT = "INSERT INTO entries (run_id, chunk, kind, path, value) VALUES (?, ?, ?, ?, ?)"
_HELD_INSERT = "INSERT OR REPLACE INTO held_evidence (run_id, path, record) VALUES (?, ?, ?)"


@dataclass(frozen=True)
class HeldEvidence:
    """A governed row's release proof, held privately beside its preview job."""

    path: str
    sha256: str
    size: int
    #: (st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns) of the file when the job read it.
    witness: tuple[int, int, int, int, int]
    #: The row's own scopes. Release adds what it inherits, read again from ``inherits``.
    scopes: tuple[frozenset[str], ...]
    #: Canonical serialization of the release-admission identity the row was decided under.
    identity: str
    #: Where the row inherits further scopes, or None: `membership.held_scope_basis`.
    inherits: Mapping[str, Any] | None = None
    #: A container member's parent binary binding, set only when release proves it again.
    parent: Any | None = None

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> HeldEvidence:
        """Decode one stored record; raises KeyError, TypeError or ValueError for a malformed one."""
        return cls(
            path=record["path"],
            sha256=record["sha256"],
            size=record["size"],
            witness=tuple(record["witness"]),
            scopes=tuple(frozenset(scope) for scope in record["scopes"]),
            identity=record["identity"],
            inherits=record.get("inherits"),
        )

#: Terminal rows older than this are pruned, beyond the newest ``RETAIN_NEWEST``.
RETAIN_SECONDS = 30 * 24 * 3600
RETAIN_NEWEST = 200
#: Longest a chunk waits for a busy mutation boundary before the job fails.
BUSY_BUDGET_SECONDS = 600.0
#: Longest one chunk holds the mutation boundary before it lets a waiting writer in. A foreground
#: writer waits ``EVERMATTER_MUTATION_TIMEOUT`` (5 s by default) for the boundary, so about one second
#: leaves it a wide margin. A chunk always writes at least one batch, so a job always progresses.
HOLD_SECONDS = 1.0
#: Most pages one chunk writes: the contract bounds a chunk by pages as well as by time.
CHUNK_PAGES = 100
#: Pages one atomic write commits inside a hold. A batch costs a fixed index and graph fan-out plus
#: a per-page share, and the hold cannot end between the pages of a batch, so a small batch keeps
#: one hold near ``HOLD_SECONDS``. Four is a judgment, not a measured optimum: review runs saw
#: 4-page batches take 2.6-6.0 s on a loaded development host.
BATCH_PAGES = 4
#: Largest field of a leaf report that the receipt keeps; a larger one is reduced to its size.
RESULT_FIELD_BYTES = 1024
#: Longest service shutdown waits for a job to reach its next checkpoint.
SHUTDOWN_JOIN_SECONDS = 5.0

_STORE_ID = "maintenance-jobs-store"


class JobStop(BaseException):
    """Stop a job at a checkpoint.

    A ``BaseException`` so a leaf's ``except Exception`` cannot swallow it. The
    runner reads ``state`` and ``code`` and records them as the job's terminal.
    """

    def __init__(self, code: str, state: str) -> None:
        super().__init__(code)
        self.code = code
        self.state = state


@dataclass
class _Live:
    """What this process holds for one running job."""

    run_id: str
    vault_root: Path
    mode: str
    operator: bool = False
    stop: threading.Event = field(default_factory=foreground_priority.StopEvent)
    #: Why ``stop`` was set: ``CANCEL_CODE`` or ``SHUTDOWN_CODE``.
    reason: str | None = None
    thread: threading.Thread | None = None
    chunks: int = 0
    committed_paths: list[str] = field(default_factory=list)
    #: Entries a preview's leaf reported as (kind, path, value), kept until the preview ends well (see ``record_planned``).
    planned: list[tuple[str, str, str | None]] = field(default_factory=list)


_JOB: contextvars.ContextVar[_Live | None] = contextvars.ContextVar("exomem_maintenance_job", default=None)
_LIVE: dict[str, _Live] = {}
#: Serializes a job's claim, sweep and status read with its registration.
_LIVE_LOCK = threading.Lock()
#: A preview must be able to leave the registry while a status read owns the claim lock.
#: Hold this lock only for in-memory registry access, never for a database operation.
_LIVE_REGISTRY_LOCK = threading.Lock()


# --------------------------------------------------------------------------- store


def store_path(vault_root: Path) -> Path:
    return state_paths.vault_state_dir(vault_root) / ".maintenance-jobs.sqlite"


@contextmanager
def _store(
    vault_root: Path, *, create: bool, bounded: bool = False, busy_seconds: float = 0.0,
) -> Iterator[sqlite3.Connection]:
    """Open the job store under the private-state ceremony; raise ``FileNotFoundError`` for a read of none."""
    root = Path(vault_root).resolve()
    path = store_path(root)
    check = request_budget.current_checkpoint() if bounded else None
    if check is not None:
        check()
    conn = None
    try:
        with (
            reserved_paths._subsystem_authority_scope("maintenance_jobs"),
            reserved_paths._identity_coordination_scope(
                root, descriptor_ids=(_STORE_ID,), identity_may_change=create,
                deadline=check.budget.deadline if check is not None else None,
            ),
            reserved_paths._sqlite_owner_target_scope(root, path, _STORE_ID, create=create) as retained,
        ):
            conn = _open(root, path, retained, create, check=check, busy_seconds=busy_seconds)
        yield conn
        if check is not None:
            check()
    except sqlite3.Error as error:
        if check is not None:
            check()
            if getattr(error, "sqlite_errorcode", 0) & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise request_budget.ReadBudgetExhausted() from None
        raise
    except (OpError, reserved_paths.SqliteIdentityBusyError) as error:
        if check is not None and (
            isinstance(error, reserved_paths.SqliteIdentityBusyError) or error.code == "MUTATION_BUSY"
        ):
            raise request_budget.ReadBudgetExhausted() from None
        raise
    finally:
        if conn is not None:
            conn.close()


@contextmanager
def _write(
    vault_root: Path, *, bounded: bool = False, before_commit: Callable[[], None] | None = None,
) -> Iterator[sqlite3.Connection]:
    """Commit a clean transaction and roll back before commit on any exception."""
    committed = False
    try:
        with _store(
            vault_root, create=True, bounded=bounded, busy_seconds=_SOURCE_PREVIEW_SQLITE_WAIT_SECONDS,
        ) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                if bounded:
                    request_budget.checkpoint()
                if before_commit is not None:
                    before_commit()
                # Once admitted, SQLite owns the atomic commit and its acknowledgement.
                conn.commit()
                committed = True
            except BaseException:
                conn.rollback()
                raise
    except request_budget.ReadBudgetExhausted:
        # A read-budget check on store exit cannot undo an acknowledged commit.
        if not committed:
            raise


def _open(
    root: Path, path: Path, retained: Path, create: bool, *,
    check: request_budget.ReadCheckpoint | None, busy_seconds: float,
) -> sqlite3.Connection:
    timeout = min(check.remaining(), busy_seconds) if check is not None else 5.0
    if create:
        retained.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(retained, timeout=timeout)
        sidecar_store.overwrite_deleted(conn)
    else:
        conn = sqlite3.connect(f"{retained.as_uri()}?mode=ro", uri=True, timeout=timeout)
    try:
        conn.row_factory = sqlite3.Row
        if check is not None:
            conn.set_progress_handler(lambda: int(check.remaining() <= 0), 1_000)
        if create:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            # Make the whole WAL family reachable while the private-state boundary is held.
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS jobs ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL UNIQUE, mode TEXT NOT NULL, "
                "flags TEXT NOT NULL, plan_id TEXT NOT NULL, why TEXT NOT NULL, surface TEXT NOT NULL, "
                "audience TEXT NOT NULL, owner TEXT NOT NULL, state TEXT NOT NULL, phase TEXT, "
                "done INTEGER NOT NULL DEFAULT 0, total INTEGER, cancel_requested INTEGER NOT NULL DEFAULT 0, "
                "cancel_why TEXT, started_at REAL NOT NULL, ended_at REAL, error_code TEXT, notes TEXT, outcome TEXT)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state, started_at)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS jobs_source_preview_snapshot ON jobs(flags, plan_id, seq DESC) "
                f"WHERE mode = '{_SOURCE_PREVIEW}' AND state = '{COMPLETED}'"
            )
            # One row per page a job wrote or tried to write, in the order the job reached it.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS entries ("
                "seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, chunk INTEGER NOT NULL, "
                "kind TEXT NOT NULL, path TEXT NOT NULL, value TEXT)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS entries_run ON entries(run_id, seq)")
            # One private record per simple preview row: hash, witness, scopes and the release
            # identity they were computed under. Never a byte of the page, never a response field.
            conn.execute(
                "CREATE TABLE IF NOT EXISTS held_evidence ("
                "run_id TEXT NOT NULL, path TEXT NOT NULL, record TEXT NOT NULL, "
                "PRIMARY KEY (run_id, path))"
            )
            conn.commit()
        reserved_paths._publish_sqlite_owner_family(root, path, _STORE_ID, conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _iso(epoch: float | None) -> str | None:
    return None if epoch is None else datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


# --------------------------------------------------------------------------- ownership and liveness


def _owner() -> tuple[str | None, Path]:
    """This process's job-owner identity and the directory its liveness is probed in."""
    from . import writer_lease

    store = writer_lease.get_manager().idempotency
    return store.owner_id, store.state_dir


def _registered_job(run_id: str) -> _Live | None:
    with _LIVE_REGISTRY_LOCK:
        return _LIVE.get(run_id)


def _owner_gone(
    row: sqlite3.Row, mine: str | None, state_dir: Path, *, registered: bool | None = None,
) -> bool:
    from . import writer_lease

    if row["owner"] == mine:
        # The probe cannot tell this process from a dead one; the live registry can.
        return not registered if registered is not None else _registered_job(row["run_id"]) is None
    return not writer_lease._probe_owner_liveness(state_dir, row["owner"])  # noqa: SLF001


def _effective_state(
    row: sqlite3.Row, mine: str | None, state_dir: Path, *, registered: bool | None = None,
) -> str:
    if row["state"] == RUNNING and _owner_gone(row, mine, state_dir, registered=registered):
        return INTERRUPTED
    return str(row["state"])


def _record_orphans(conn: sqlite3.Connection) -> None:
    """Mark every running row whose owner is gone as interrupted. Call inside a write transaction."""
    mine, state_dir = _owner()
    now = time.time()
    for row in conn.execute("SELECT * FROM jobs WHERE state = ?", (RUNNING,)).fetchall():
        if _owner_gone(row, mine, state_dir):
            conn.execute(
                "UPDATE jobs SET state = ?, ended_at = ?, error_code = ? WHERE run_id = ? AND state = ?",
                (INTERRUPTED, now, OWNER_GONE_CODE, row["run_id"], RUNNING),
            )


def sweep_dead(vault_root: Path) -> int:
    """Record the running jobs whose process is gone as interrupted; touch nothing if there is no store."""
    with _LIVE_LOCK:
        try:
            with _store(vault_root, create=False) as probe:
                if probe.execute("SELECT 1 FROM jobs WHERE state = ? LIMIT 1", (RUNNING,)).fetchone() is None:
                    return 0
        except FileNotFoundError:
            return 0
        with _store(vault_root, create=True) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                before = conn.total_changes
                _record_orphans(conn)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            return conn.total_changes - before


# --------------------------------------------------------------------------- owner-only access


def is_owner(vault_root: Path) -> bool:
    """Whether the calling principal is the vault owner with unrestricted access."""
    from .governance import raw_protection
    from .governance.principal import effective_principal

    who = effective_principal()
    return bool(raw_protection.is_owner(who) and raw_protection.has_unrestricted_access(Path(vault_root), who))


def require_owner(vault_root: Path) -> None:
    """Refuse every caller but the vault owner, naming no job."""
    if not is_owner(vault_root):
        raise OpError(
            "MAINTENANCE_OWNER_REQUIRED",
            "maintenance jobs are owner-only",
            "Sign in as the vault owner to start, read or cancel a maintenance job.",
            details={"status": "terminal", "committed": False},
        )


def require_plan(mode: str, kwargs: Mapping[str, Any]) -> None:
    """Refuse a remote plan-bound write that carries no reviewed plan and reason."""
    if kwargs.get("plan_id") and kwargs.get("why"):
        return
    raise OpError(
        "MAINTENANCE_PLAN_REQUIRED",
        f"a remote {mode} write needs the plan_id of its preview and a one-line why",
        f"Preview {mode} with dry_run=true, then repeat it with dry_run=false, that plan_id and a why.",
        details={"status": "terminal", "committed": False},
    )


def plan_identity(mode: str, flags: Mapping[str, Any], entries: Iterable[Sequence[str]]) -> str:
    """The `plan_id` of one plan: its mode, the flags that change its work, and its sorted entries.

    A preview and a job's re-plan both compute it, so a `plan_id` names exactly the work the job would do.
    An entry is the strings that say what the plan does to one page, for example its path and content hashes.
    """
    payload = json.dumps(
        {"mode": mode, "flags": dict(flags), "pages": sorted(list(entry) for entry in entries)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def require_current_plan(mode: str, planned: str, fresh: str, what: str) -> None:
    """Refuse a job whose plan changed since the preview, before it writes anything.

    `planned` is the `plan_id` the owner reviewed, `fresh` the one this run computed again, and
    `what` names what the plan covers, for the owner reading the refusal.
    """
    if planned == fresh:
        return
    raise OpError(
        "STALE_MAINTENANCE_PLAN",
        f"{what} changed since the preview",
        f"Preview {mode} again, then start the new plan_id.",
        details={"status": "terminal", "committed": False, "plan_id": fresh},
    )


def is_job_write(kwargs: Mapping[str, Any]) -> bool:
    """Whether these arguments run a job kind's committing leaf (the dispatch a job thread makes)."""
    return (
        kwargs.get("mode") in JOB_MODES
        and kwargs.get("plan_id") is not None
        and kwargs.get("dry_run") is False
    )


def is_job_start(
    kwargs: Mapping[str, Any], *, write_side: bool, request_bound_surface: bool
) -> bool:
    """Whether these arguments start a plan-bound job on a request-bound surface."""
    return (
        write_side
        and request_bound_surface
        and kwargs.get("mode") in JOB_MODES
        and kwargs.get("plan_id") is not None
        and kwargs.get("why") is not None
    )


def is_job_cancel(kwargs: Mapping[str, Any]) -> bool:
    """Whether these arguments ask a job to stop. A cancel flags the job's row and its stop signal; it writes no page."""
    return kwargs.get("mode") == MODE_CANCEL


def is_job_preview(kwargs: Mapping[str, Any]) -> bool:
    """Whether these arguments, already known to be read-only, preview a job kind's plan.

    A call that names a `plan_id` or a `why` is not a preview: it stays on the synchronous path,
    where the leaf refuses it as it always has.
    """
    return kwargs.get("mode") in PREVIEW_JOB_MODES and kwargs.get("plan_id") is None and kwargs.get("why") is None


# --------------------------------------------------------------------------- views

#: What an entry of a job's receipt says about its page. ``PENDING`` is a write that was
#: about to start: it reads as ``outcome_unknown`` once the job has ended with it unsettled.
_COMMITTED = "committed"
_SKIPPED = "skipped_changed"
_PENDING = "pending"
_UNKNOWN = "outcome_unknown"
#: What a preview's receipt lists. A preview writes nothing, so no write kind appears beside these.
#: ``planned`` is a page its plan would write; the other two name what a leaf must report beside its plan.
_PLANNED = "planned"
IDENTITY_ISSUE = "identity_issue"  # a page with a duplicate or malformed exomem_id
SKIPPED_PAGE = "skipped"  # a page the plan passes over; its value is the reason
BODY_NAMES_KEY = "body_names_key"  # a page whose body names the key that the plan changes
NOT_RECORDED_PAGE = "not_recorded"  # a page that a rollback cannot tell was rewritten here


def _in_open_folders(conn: sqlite3.Connection, vault_root: Path) -> str:
    """The rest of a WHERE clause that keeps the entries of open folders; a run purges the rows of closed pages too."""
    kept = access.open_rows(conn, vault_root, "path", "value")
    return kept and f" AND {kept}"


def _totals(conn: sqlite3.Connection, vault_root: Path, run_id: str | None = None) -> dict[str, dict[str, int]]:
    """Entry counts per job and kind, in one query."""
    rows = conn.execute(
        "SELECT run_id, kind, COUNT(*) AS n FROM entries "
        + ("WHERE run_id = ? " if run_id is not None
           else "WHERE run_id IN (SELECT run_id FROM jobs WHERE mode != ?) ")
        + _in_open_folders(conn, vault_root) + " GROUP BY run_id, kind",
        (run_id,) if run_id is not None else (_SOURCE_PREVIEW,),
    ).fetchall()
    totals: dict[str, dict[str, int]] = {}
    for row in rows:
        totals.setdefault(row["run_id"], {})[row["kind"]] = row["n"]
    return totals


def _job_metadata(row: sqlite3.Row) -> dict[str, Any]:
    mine, state_dir = _owner()
    state = _effective_state(row, mine, state_dir)
    swept = state != row["state"]
    flags = json.loads(row["flags"])
    preview = bool(flags.pop(_PREVIEW_FLAG, False))
    flags.pop(_OPERATOR_CELL, None)
    return {
        "run_id": row["run_id"],
        "mode": row["mode"],
        "preview": preview,
        "flags": flags,
        # A preview has neither yet: its plan_id is in its receipt once it ends, and it takes no why.
        "plan_id": row["plan_id"] or None,
        "why": row["why"] or None,
        "surface": row["surface"],
        "principal": row["audience"],
        "state": state,
        "phase": row["phase"],
        # `total` stays None until the leaf knows it; 0 would read as "nothing to do".
        "progress": {"done": row["done"], "total": row["total"]},
        "cancel_requested": bool(row["cancel_requested"]),
        "started_at": _iso(row["started_at"]),
        "ended_at": _iso(row["ended_at"]),
        "error_code": OWNER_GONE_CODE if swept else row["error_code"],
    }


def _view(
    conn: sqlite3.Connection, vault_root: Path, row: sqlite3.Row, counts: Mapping[str, int], *, full: bool
) -> dict[str, Any]:
    view = _job_metadata(row)
    state = view["state"]
    totals = {
        "committed": counts.get(_COMMITTED, 0),
        "skipped_changed": counts.get(_SKIPPED, 0),
        # A write that was about to start in a job that is no longer running may have happened.
        _UNKNOWN: counts.get(_PENDING, 0) if state != RUNNING else 0,
        _PLANNED: counts.get(_PLANNED, 0),
    }
    view.update(totals)
    if full and state != RUNNING:
        stored = json.loads(row["outcome"]) if row["outcome"] else {}
        entries = sum(counts.values())
        view["receipt"] = {
            **totals,
            # A preview's entries sit in chunk 0 and belong to no write chunk; a write's chunks count from 1.
            "chunks": conn.execute(
                "SELECT COUNT(DISTINCT chunk) FROM entries WHERE run_id = ? AND chunk > 0"
                + _in_open_folders(conn, vault_root), (row["run_id"],)
            ).fetchone()[0],
            **access.without_excluded(vault_root, {
                "notes": json.loads(row["notes"]) if row["notes"] else {},
                "result": stored.get("result"),
                "error": stored.get("error"),
            }),
            # The paths and minted IDs are not in this read; pass this as `cursor` to read them.
            "next_cursor": "0" if entries else None,
        }
    return view


def _job_view(conn: sqlite3.Connection, vault_root: Path, row: sqlite3.Row, *, full: bool) -> dict[str, Any]:
    counts = _totals(conn, vault_root, row["run_id"]).get(row["run_id"], {})
    return _view(conn, vault_root, row, counts, full=full)


def _not_found() -> OpError:
    return OpError("NOT_FOUND", "no maintenance job has this run_id", "List jobs with mode maintenance-job.")


@contextmanager
def _read_job(vault_root: Path, run_id: str) -> Iterator[tuple[sqlite3.Connection, sqlite3.Row]]:
    require_owner(vault_root)
    try:
        with _LIVE_LOCK, _store(vault_root, create=False) as conn:
            row = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None or row["mode"] == _SOURCE_PREVIEW:
                raise _not_found()
            yield conn, row
    except FileNotFoundError:
        raise _not_found() from None


def job_status(vault_root: Path, run_id: str, cursor: str | None = None) -> dict[str, Any]:
    """One job's state, or with a `cursor` one page of the paths its receipt lists."""
    with _read_job(vault_root, run_id) as (conn, row):
        view = _job_view(conn, vault_root, row, full=cursor is None)
        return view if cursor is None else _page(conn, view, cursor, only=_in_open_folders(conn, vault_root))


def operator_job_status(
    vault_root: Path, run_id: str, cell_id: str, *, receipt: bool = False, reviewed_plan: bool = False,
) -> dict[str, Any]:
    """Read operator progress and the bounded terminal summary from the job row."""
    from . import identity_rewrite

    with _read_job(vault_root, run_id) as (_, row):
        issuing_cell = json.loads(row["flags"]).get(_OPERATOR_CELL)
        if row["surface"] != identity_rewrite.CLOUD_OPERATOR_SURFACE or issuing_cell != cell_id:
            raise _not_found()
        view = _job_metadata(row)
        if receipt and view["state"] != RUNNING:
            notes = json.loads(row["notes"] or "{}")
            view["receipt"] = notes.get(_OPERATOR_SUMMARY, {}) if view["state"] == COMPLETED else {}
            view["receipt"].update(notes.get(_OPERATOR_TOTALS, {}))
        if reviewed_plan and view["preview"] and view["state"] == COMPLETED:
            view["plan_id"] = json.loads(row["outcome"])["result"]["plan_id"]
        return view


def _entry_payload(kind: str, path: str, value: str | None, *, chunk: int | None = None) -> dict[str, Any]:
    entry = {"kind": kind, "path": path}
    if chunk is not None:
        entry = {"chunk": chunk, **entry}
    if value is not None:
        entry["value"] = value
    return entry


def _page(
    conn: sqlite3.Connection, view: Mapping[str, Any], cursor: str, *, source_preview: bool = False,
    only: str = "",
) -> dict[str, Any]:
    """The entries of a finished job after `cursor` that `only` keeps, as many as fit in half the response bound."""
    from . import query_data

    if view["state"] == RUNNING:
        raise OpError(
            "MAINTENANCE_JOB_RUNNING",
            "a running job has no receipt to page yet",
            "Read the job with mode maintenance-job until its state is not running.",
        )
    try:
        after = int(cursor)
    except ValueError:
        after = -1
    sqlite_max_rowid = (1 << 63) - 1
    if after < 0 or (source_preview and after > sqlite_max_rowid):
        raise OpError(
            "INVALID_ARGUMENTS",
            "cursor is not a next_cursor of this job's receipt",
            "Pass the receipt's next_cursor, or the next_cursor of the previous page.",
        )
    limit = query_data.MAX_RESPONSE_BYTES // 2
    entries: list[dict[str, Any]] = []
    size = 0
    last = after
    more = False
    statement = f"SELECT seq, chunk, kind, path, value FROM entries WHERE run_id = ? AND seq > ?{only} ORDER BY seq"
    run_id = view["run_id"]
    ordinal_base = 0
    params = (run_id, after)
    if source_preview:
        # Private entries occupy one contiguous range. Keep its global allocation out of the cursor.
        first = conn.execute(
            "SELECT seq FROM entries WHERE run_id = ? ORDER BY seq LIMIT 1", (run_id,),
        ).fetchone()
        if first is not None:
            ordinal_base = int(first["seq"]) - 1
        statement += " LIMIT ?"
        params = (run_id, min(after + ordinal_base, sqlite_max_rowid), _SOURCE_PREVIEW_PAGE_ROWS + 1)
    for row in conn.execute(statement, params):
        if source_preview:
            request_budget.checkpoint()
            if len(entries) == _SOURCE_PREVIEW_PAGE_ROWS:
                more = True
                break
        entry = _entry_payload(
            _UNKNOWN if not source_preview and row["kind"] == _PENDING else row["kind"],
            row["path"], row["value"], chunk=None if source_preview else row["chunk"],
        )
        text = _canonical(entry)
        cost = (len(text.encode("utf-8")) if source_preview else len(text)) + 1
        if source_preview and cost > limit:
            raise OpError("RECLASSIFICATION_PREVIEW_UNAVAILABLE", "The stored preview page is unavailable.")
        if entries and size + cost > limit:
            more = True
            break
        entries.append(entry)
        size += cost
        last = row["seq"]
    return {
        "run_id": view["run_id"],
        "state": view["state"],
        "entries": entries,
        "next_cursor": str(last - ordinal_base) if more else None,
    }


def job_list(vault_root: Path) -> dict[str, Any]:
    require_owner(vault_root)
    try:
        with _LIVE_LOCK, _store(vault_root, create=False) as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE mode != ? ORDER BY started_at DESC, seq DESC", (_SOURCE_PREVIEW,),
            ).fetchall()
            totals = _totals(conn, vault_root)
            return {"jobs": [_view(conn, vault_root, row, totals.get(row["run_id"], {}), full=False) for row in rows]}
    except FileNotFoundError:
        return {"jobs": []}


def request_cancel(vault_root: Path, run_id: str, why: str) -> dict[str, Any]:
    """Ask a running job to stop at its next checkpoint; a terminal job is returned unchanged.

    A replay of the same cancel within the dispatcher's implicit retry window (600 s) returns the
    view stored with the first call, not a fresh read of the job.
    """
    require_owner(vault_root)
    with _LIVE_LOCK:
        try:
            with _store(vault_root, create=True) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    _record_orphans(conn)
                    row = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
                    if row is None or row["mode"] == _SOURCE_PREVIEW:
                        raise _not_found()
                    if row["state"] == RUNNING:
                        conn.execute(
                            "UPDATE jobs SET cancel_requested = 1, cancel_why = ? WHERE run_id = ?",
                            (why, run_id),
                        )
                    conn.commit()
                except BaseException:
                    conn.rollback()
                    raise
                live = _registered_job(run_id)
                if live is not None and row["state"] == RUNNING:
                    live.reason = live.reason or CANCEL_CODE
                    live.stop.set()
                row = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
                return _job_view(conn, vault_root, row, full=True)
        except FileNotFoundError:
            raise _not_found() from None


# --------------------------------------------------------------------------- start


def start_source_preview(
    vault_root: Path,
    *,
    binding: str,
    request_key: str,
    snapshot_key: str,
    build: Callable[[threading.Event], tuple[Mapping[str, Any], Iterable[tuple[str, str, str | None]], ...]],
) -> dict[str, Any]:
    """Start or join a private read job after the caller proves Source preview access.

    ``build`` returns ``(summary, entries)`` or ``(summary, entries, held)`` where ``held`` maps a
    report row's path to its private release evidence record — one row each, never page bytes and
    never response fields."""
    job, _ = _claim(
        vault_root,
        mode=_SOURCE_PREVIEW,
        flags={"binding": binding, "request": request_key},
        # The plan identity is the snapshot this private preview records. It grants no read access.
        plan_id=snapshot_key,
        why="",
        surface=SURFACE,
        audience="",
        launch=lambda live: _launch_thread(live, _run_source_preview, build),
    )
    return job


def source_preview_status(
    vault_root: Path,
    *,
    binding: str,
    request_key: str,
    snapshot_key: str | None,
    run_id: str,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Read the private job under the caller's current admission and request proof."""
    try:
        with request_budget.locked(_LIVE_LOCK):
            # Capture liveness before the SQLite snapshot. A later commit can retire the
            # worker while this reader still sees its old RUNNING row.
            registered = _registered_job(run_id) is not None
            # The job's own writes close their connection after each commit, which checkpoints the WAL under
            # an exclusive lock; a reader that waits for nothing meets that close and answers busy.
            with _store(
                vault_root, create=False, bounded=True, busy_seconds=_SOURCE_PREVIEW_SQLITE_WAIT_SECONDS,
            ) as conn:
                conn.execute("BEGIN")
                row = conn.execute(
                    "SELECT * FROM jobs WHERE run_id = ? AND mode = ? AND flags = ?",
                    (run_id, _SOURCE_PREVIEW, _canonical({"binding": binding, "request": request_key})),
                ).fetchone()
                if row is None:
                    raise FileNotFoundError
                state = _effective_state(row, *_owner(), registered=registered)
                view = {"run_id": run_id, "state": state}
                if state == FAILED:
                    return {**view, "error_code": _source_preview_error_code(row["error_code"])}
                if state != COMPLETED:
                    return view
                snapshot_current = None if snapshot_key is None else row["plan_id"] == snapshot_key
                if cursor is not None:
                    return {**_page(conn, view, cursor, source_preview=True), "snapshot_current": snapshot_current}
                outcome = json.loads(row["outcome"])
                return {
                    **view, "snapshot_current": snapshot_current, "result": outcome["result"],
                    "next_cursor": "0" if outcome["has_entries"] else None,
                }
    except FileNotFoundError:
        raise OpError("NOT_FOUND", "No Source preview matches this request.") from None


def source_preview_held_evidence(
    vault_root: Path, run_id: str, paths: Iterable[str],
) -> dict[str, HeldEvidence]:
    """The private release evidence a completed preview job held for ``paths``, if it held any."""
    wanted = list(dict.fromkeys(paths))
    if not wanted:
        return {}
    try:
        with request_budget.locked(_LIVE_LOCK), _store(
            vault_root, create=False, bounded=True, busy_seconds=_SOURCE_PREVIEW_SQLITE_WAIT_SECONDS,
        ) as conn:
            conn.execute("BEGIN")
            rows = conn.execute(
                f"SELECT path, record FROM held_evidence WHERE run_id = ? "
                f"AND path IN ({','.join('?' * len(wanted))})",
                (run_id, *wanted),
            ).fetchall()
    except sqlite3.OperationalError:
        return {}
    held: dict[str, HeldEvidence] = {}
    for row in rows:
        try:
            held[row["path"]] = HeldEvidence.from_record(json.loads(row["record"]))
        except (KeyError, TypeError, ValueError):
            continue
    return held


def start_leaf(
    command: Any, injected: tuple[Any, ...], kwargs: Mapping[str, Any], *, run_id: str | None = None,
    operator_cell: str | None = None,
) -> Callable[..., Any]:
    """The leaf that replaces a plan-bound command's own on a request-bound surface.

    Captures the caller at admission, so the job runs as the principal that was
    admitted. The request that calls it only claims the job and returns a handle.
    The arguments of a write name its plan (`is_job_write`); any other are a preview, which runs read-only.
    """
    from . import capabilities
    from .governance import principal as principal_module

    principal = principal_module.effective_principal()
    admitted_surface = capabilities.current_active_surface()
    arguments = dict(kwargs)

    def start(*_ignored: Any, **_also_ignored: Any) -> dict[str, Any]:
        from . import identity_rewrite

        if arguments.get("mode") == identity_rewrite.REWRITE_MODE and is_job_write(arguments):
            # Admission must run before deduplication can return another caller's write handle.
            identity_rewrite.require_operator_start()
        return _start(command, injected, arguments, principal, admitted_surface, run_id, operator_cell)

    return start


def _start(
    command: Any,
    injected: tuple[Any, ...],
    kwargs: dict[str, Any],
    principal: Any,
    admitted_surface: Any,
    run_id: str | None,
    operator_cell: str | None,
) -> dict[str, Any]:
    from . import capabilities

    vault_root = Path(injected[0])
    mode = str(kwargs["mode"])
    preview = not is_job_write(kwargs)
    # Only the arguments the mode's plan binds: defaults that every surface fills differently stay out of the identity.
    flags = {name: kwargs[name] for name in JOB_FLAGS[mode] if kwargs.get(name) is not None}
    if preview:
        flags[_PREVIEW_FLAG] = True
    surface = admitted_surface.surface if admitted_surface is not None else SURFACE
    if operator_cell is not None:
        flags[_OPERATOR_CELL] = operator_cell
    job, started = _claim(
        vault_root,
        mode=mode,
        flags=flags,
        # A preview has no plan_id until it ends and takes no why; the store needs a value in both columns.
        plan_id="" if preview else str(kwargs["plan_id"]),
        why="" if preview else str(kwargs["why"]),
        surface=surface,
        audience=principal.audience_id,
        launch=lambda live: _launch(live, command, injected, kwargs, principal, admitted_surface),
        run_id=run_id,
    )
    handle = {
        "run_id": job["run_id"],
        "state": job["state"],
        "mode": job["mode"],
        "preview": job["preview"],
        "plan_id": job["plan_id"],
        "started": started,
        "next": capabilities.active_call_route(command.name, {"mode": MODE_STATUS, "run_id": job["run_id"]}),
    }
    return handle


def _claim(
    vault_root: Path,
    *,
    mode: str,
    flags: dict[str, Any],
    plan_id: str,
    why: str,
    surface: str,
    audience: str,
    launch: Callable[[_Live], threading.Thread],
    run_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Record the one running job, or join an identical one, and launch a new job's thread.

    Runs under ``BEGIN IMMEDIATE``: orphans are recorded first, a running job
    with the same mode, flags and plan is returned, and any other running job
    refuses. Registration of the thread happens before ``_LIVE_LOCK`` is released.
    """
    mine, _ = _owner()
    if mine is None:
        raise OpError(
            "MAINTENANCE_JOB_UNAVAILABLE",
            "this service has no job owner identity, so a job could not be told apart from an orphan",
            "Restart the service, then repeat the start.",
            details={"status": "terminal", "committed": False},
        )
    flags_json = _canonical(flags)
    caller_supplied_id = run_id is not None
    run_id = run_id or uuid.uuid4().hex
    source_preview = mode == _SOURCE_PREVIEW
    lock = request_budget.locked(_LIVE_LOCK) if source_preview else _LIVE_LOCK
    with lock, _store(
        vault_root, create=True, bounded=source_preview, busy_seconds=_SOURCE_PREVIEW_SQLITE_WAIT_SECONDS,
    ) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _record_orphans(conn)
            if caller_supplied_id:
                # Another retry may have claimed this ID while the caller read the preview.
                previous = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
                if previous is not None:
                    if (previous["mode"], previous["flags"], previous["plan_id"], previous["surface"]) != (
                        mode, flags_json, plan_id, surface,
                    ):
                        raise OpError("MAINTENANCE_JOB_ID_CONFLICT", "Take a fresh preview and check it before starting.")
                    conn.commit()
                    return _job_metadata(previous), False
            if source_preview:
                previous = conn.execute(
                    "SELECT run_id, state FROM jobs "
                    f"WHERE mode = '{_SOURCE_PREVIEW}' AND state = '{COMPLETED}' AND flags = ? AND plan_id = ? "
                    "ORDER BY seq DESC LIMIT 1", (flags_json, plan_id),
                ).fetchone()
                if previous is not None:
                    conn.commit()
                    return dict(previous), False
            running = conn.execute("SELECT * FROM jobs WHERE state = ? ORDER BY seq", (RUNNING,)).fetchall()
            for row in running:
                if not caller_supplied_id and row["mode"] == mode and row["flags"] == flags_json and row["plan_id"] == plan_id:
                    conn.commit()
                    if source_preview:
                        return {"run_id": row["run_id"], "state": RUNNING}, False
                    return _job_metadata(row), False
            if running:
                if source_preview:
                    from .reclassify_source import preview_warming

                    raise preview_warming()
                if running[0]["mode"] == _SOURCE_PREVIEW:
                    raise OpError(
                        "MAINTENANCE_JOB_ACTIVE", "another background job is running", "Wait, then start again.",
                        details={"status": "terminal", "committed": False},
                    )
                raise OpError(
                    "MAINTENANCE_JOB_ACTIVE",
                    "another maintenance job is running",
                    "Read it with mode maintenance-job, wait for it to finish, or cancel it, then start again.",
                    details={
                        "status": "terminal",
                        "committed": False,
                        "run_id": running[0]["run_id"],
                        # The call that reads the running job: the agent learns its run id from this call alone.
                        "retry_call": {"mode": MODE_STATUS, "run_id": running[0]["run_id"]},
                    },
                )
            if not source_preview:
                _prune(conn)
            operator = _OPERATOR_CELL in flags
            notes = _canonical({_OPERATOR_TOTALS: {_COMMITTED: 0, _SKIPPED: 0, _UNKNOWN: 0}}) if operator else None
            conn.execute(
                "INSERT INTO jobs (run_id, mode, flags, plan_id, why, surface, audience, owner, state, started_at, notes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, mode, flags_json, plan_id, why, surface, audience, mine, RUNNING, time.time(), notes),
            )
            live = _Live(run_id=run_id, vault_root=Path(vault_root).resolve(), mode=mode, operator=operator)
            with _LIVE_REGISTRY_LOCK:
                _LIVE[run_id] = live
            conn.commit()
        except BaseException:
            conn.rollback()
            _forget_live(run_id)
            raise
        try:
            live.thread = launch(live)
        except BaseException:
            _forget_live(run_id)
            conn.execute(
                "UPDATE jobs SET state = ?, ended_at = ?, error_code = ? WHERE run_id = ?",
                (FAILED, time.time(), "JOB_NOT_STARTED", run_id),
            )
            conn.commit()
            raise
        if source_preview:
            return {"run_id": run_id, "state": RUNNING}, True
        row = conn.execute("SELECT * FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
        return _job_metadata(row), True


def _prune(conn: sqlite3.Connection) -> None:
    """Drop terminal jobs older than the retention window, beyond the newest ``RETAIN_NEWEST``."""
    cutoff = time.time() - RETAIN_SECONDS
    stale = "state != ? AND ended_at < ? AND run_id NOT IN (SELECT run_id FROM jobs ORDER BY started_at DESC, seq DESC LIMIT ?)"
    params = (RUNNING, cutoff, RETAIN_NEWEST)
    conn.execute(f"DELETE FROM entries WHERE run_id IN (SELECT run_id FROM jobs WHERE {stale})", params)
    conn.execute(f"DELETE FROM held_evidence WHERE run_id IN (SELECT run_id FROM jobs WHERE {stale})", params)
    conn.execute(f"DELETE FROM jobs WHERE {stale}", params)


# --------------------------------------------------------------------------- runner


def _launch(
    live: _Live,
    command: Any,
    injected: tuple[Any, ...],
    kwargs: dict[str, Any],
    principal: Any,
    admitted_surface: Any,
) -> threading.Thread:
    return _launch_thread(live, _run, command, injected, kwargs, principal, admitted_surface)


def _launch_thread(live: _Live, run: Callable[..., None], *args: Any) -> threading.Thread:
    # A fresh context: the request's write fence, mutation trace, post-terminal lists and
    # time budget belong to a request that has ended by the time most of the job runs.
    context = contextvars.Context()
    thread = threading.Thread(
        target=context.run,
        args=(run, live, *args),
        name=f"maintenance-job-{live.run_id[:8]}",
        daemon=True,
    )
    thread.start()
    return thread


def _checked_preview_rows(rows: Iterable[Any]) -> Iterator[Any]:
    """Check the job allowance while staging rows and while sending them to SQLite."""
    for row in rows:
        raise_if_stopped()
        request_budget.checkpoint()
        yield row


def _run_source_preview(
    live: _Live,
    build: Callable[[threading.Event], tuple[Mapping[str, Any], Iterable[tuple[str, str, str | None]]]],
) -> None:
    from . import query_data

    started = time.monotonic()
    budget = request_budget.RequestBudget(seconds=_SOURCE_PREVIEW_SECONDS, entry=started)
    work = request_budget.RequestBudget(
        seconds=_SOURCE_PREVIEW_SECONDS - _SOURCE_PREVIEW_TERMINAL_SECONDS, entry=started,
    )
    check = request_budget.ReadCheckpoint(work, bound_disclosure=True)
    state, error_code, outcome = FAILED, _SOURCE_PREVIEW_FAILED, {}
    published = None
    held: list[tuple[str, str]] | None = None
    _JOB.set(live)
    try:
        with request_budget.checking(check):
            try:
                with foreground_priority.background_job(), foreground_priority.bulk(stop=live.stop):
                    built = build(live.stop)
                    summary, entries = built[0], built[1]
                    if len(built) > 2 and built[2]:
                        held = [
                            (path, _canonical(record))
                            for path, record in _checked_preview_rows(built[2].items())
                        ]
                    buffer = []
                    limit = query_data.MAX_RESPONSE_BYTES // 2
                    for kind, path, value in _checked_preview_rows(entries):
                        payload = _entry_payload(kind, path, value)
                        if len(_canonical(payload).encode("utf-8")) + 1 > limit:
                            raise ValueError("Source preview entry exceeds its receipt limit")
                        buffer.append((kind, path, value))
                    result = dict(summary)
                    if len(_canonical(result).encode("utf-8")) > limit:
                        raise ValueError("Source preview summary exceeds its receipt limit")
                published = buffer
                state, error_code = COMPLETED, None
                outcome = {"result": result, "has_entries": bool(published)}
            except JobStop as stop:
                state, error_code = stop.state, stop.code
            except foreground_priority.BulkCancelled:
                state, error_code = _stopped(live)
            except Exception as error:  # noqa: BLE001 - worker terminal
                if live.stop.is_set():
                    state, error_code = _stopped(live)
                else:
                    error_code = _source_preview_error_code(error.code if isinstance(error, OpError) else None)
            _save_terminal(
                live, state, error_code, outcome, bounded=True,
                preview_entries=published, preview_held=held,
            )
    except (JobStop, request_budget.ReadBudgetExhausted):
        state, error_code = _stopped(live) if live.stop.is_set() else (INTERRUPTED, _SOURCE_PREVIEW_DEADLINE)
        try:
            with request_budget.checking_budget(budget):
                _save_terminal(live, state, error_code, {}, bounded=True, prune_preview=False)
        except request_budget.ReadBudgetExhausted:
            # A busy store can still prevent the short update. The next claim or sweep
            # records the interrupted orphan after this worker leaves the live registry.
            pass
    finally:
        _forget_live(live.run_id)


def _stopped(live: _Live) -> tuple[str, str]:
    if live.reason == SHUTDOWN_CODE:
        return INTERRUPTED, SHUTDOWN_CODE
    return CANCELLED, CANCEL_CODE


def _source_preview_error_code(code: str | None) -> str:
    return code if code is not None and code in _SOURCE_PREVIEW_PUBLIC_ERRORS else _SOURCE_PREVIEW_FAILED


def may_leave_store_thread() -> bool:
    """Whether a store-mode call may run beside the store thread and visit it for each hold (``in_hold``).

    Not under ``EVERMATTER_WIDE_MUTATION_BOUNDARY``: the dispatch then holds the boundary for the whole call on
    its own thread, which a hold on another thread could not take (``HopUnderBoundary``). One answer for
    every route that leaves the store thread, so that none can drift from the switch.
    """
    return not os.environ.get("EVERMATTER_WIDE_MUTATION_BOUNDARY")


@contextmanager
def _beside_store_thread(live: _Live, command: Any, kwargs: Mapping[str, Any]) -> Iterator[None]:
    """Keep a job's committing dispatch on the job's own thread in a store-mode vault.

    The dispatcher sends a store-mode write to the store thread as one request
    (``writer_lease._collection_store_thread``). A job's leaf would keep that thread for its whole
    run: every other request would be refused as busy, and a cancel would wait behind the job that
    it stops. Under ``request_execution`` the dispatcher runs the leaf on this thread, and each
    hold of the leaf visits the store thread as one request (``in_hold``). A preview writes
    nothing and keeps its route, as does a call that may not leave the store thread
    (``may_leave_store_thread``).
    """
    from .collection_store import runtime as store_runtime
    from .collection_store.source_dependencies import request_execution
    from .vault_store import mode as store_mode

    root = Path(live.vault_root).resolve()
    if (
        not is_job_write(kwargs)
        or not may_leave_store_thread()
        or not store_mode.store_mode_active(root)
    ):
        yield
        return
    # Without a service this refuses, as the dispatcher's own route does.
    with request_execution(store_runtime.route(command.name, root, kwargs, write=True)):
        yield


def _run(
    live: _Live,
    command: Any,
    injected: tuple[Any, ...],
    kwargs: dict[str, Any],
    principal: Any,
    admitted_surface: Any,
) -> None:
    from . import capabilities, foreground_priority, writer_lease
    from .governance import principal as principal_module

    descriptor = (
        replace(admitted_surface, surface=SURFACE)
        if admitted_surface is not None
        else capabilities.ActiveSurfaceDescriptor(SURFACE, "full", True, (command.name,))
    )
    state, error_code, outcome = FAILED, "INTERNAL", {}
    try:
        with (
            principal_module.request_scope(principal),
            capabilities.active_surface(descriptor),
            principal_module.invocation_scope(),
            foreground_priority.background_job(),
            foreground_priority.bulk(stop=live.stop),
            _beside_store_thread(live, command, kwargs),
        ):
            _JOB.set(live)
            # `graph_sync` is an operational field: a job that asks for the compact reply reads it from the
            # full one, and its receipt keeps the compact reply.
            compact = not command.read_only and kwargs.get("response_detail", "compact") == "compact"
            result = writer_lease.invoke_command(
                command, *injected, mutation_request_id=live.run_id,
                **({**kwargs, "response_detail": "full"} if compact else kwargs),
            )
            diagnostics = result.get("diagnostics") if isinstance(result, Mapping) else None
            operational = diagnostics.get("operational") if isinstance(diagnostics, Mapping) else None
            if isinstance(operational, Mapping) and "graph_sync" in operational:
                # The dispatcher joined the graph after the leaf, so its outcome replaces the leaf's "pending".
                note(graph=operational["graph_sync"])
            if compact and isinstance(result, Mapping):
                result = {key: value for key, value in result.items() if key != "diagnostics"}
            # Only a preview that ended well lists its entries: a stopped one has no plan_id to start from.
            for kind in dict.fromkeys(kind for kind, _, _ in live.planned):
                _insert(live, 0, kind, [(path, value) for entry, path, value in live.planned if entry == kind])
        state, error_code, outcome = COMPLETED, None, {"result": _bounded(result)}
    except JobStop as stop:
        state, error_code, outcome = stop.state, stop.code, {}
    except foreground_priority.BulkCancelled:
        state, error_code = _stopped(live)
        outcome = {}
    except Exception as error:  # noqa: BLE001 - every leaf failure becomes the job's recorded terminal
        state = INTERRUPTED if _needs_reconciliation(error) else FAILED
        error_code, outcome = _error_code(error), {"error": _error_record(error)}
    finally:
        _finish(live, state, error_code, outcome)


def _needs_reconciliation(error: BaseException) -> bool:
    """A writer error can leave the mutation unresolved or committed without a full reply."""
    details = getattr(error, "details", None)
    return isinstance(details, Mapping) and details.get("status") in ("uncertain", "committed")


def _error_code(error: BaseException) -> str:
    return str(getattr(error, "code", None) or type(error).__name__)


def _error_record(error: BaseException) -> dict[str, Any]:
    details = getattr(error, "details", None)
    return {
        "code": _error_code(error),
        "message": str(getattr(error, "message", None) or getattr(error, "reason", None) or error),
        "remediation": getattr(error, "remediation", None),
        "details": _bounded(dict(details)) if isinstance(details, Mapping) else {},
    }


def _bounded(report: Any) -> Any:
    """A leaf report as the receipt keeps it: a field too large to read in one response becomes its size.

    The paths a job wrote are in the receipt's entries, so a report that lists them again loses nothing.
    """
    if not isinstance(report, Mapping):
        return report
    return {
        key: {"omitted": len(value)}
        if isinstance(value, (list, dict)) and len(_canonical(value)) > RESULT_FIELD_BYTES
        else value
        for key, value in report.items()
    }


def _save_terminal(
    live: _Live, state: str, error_code: str | None, outcome: dict[str, Any],
    *, bounded: bool = False, prune_preview: bool = True,
    preview_entries: list[tuple[str, str, str | None]] | None = None,
    preview_held: list[tuple[str, str]] | None = None,
) -> None:
    """Record a terminal and any complete report in one job-store transaction."""
    before_commit = raise_if_stopped if preview_entries is not None else None
    with _write(live.vault_root, bounded=bounded, before_commit=before_commit) as conn:
        if live.mode == _SOURCE_PREVIEW and prune_preview:
            _prune(conn)
        if preview_entries is not None:
            raise_if_stopped()
        saved = conn.execute(
            "UPDATE jobs SET state = ?, ended_at = ?, error_code = ?, outcome = ? WHERE run_id = ? AND state = ?",
            (state, time.time(), error_code, _canonical(outcome), live.run_id, RUNNING),
        )
        if preview_entries and saved.rowcount:
            conn.executemany(_ENTRY_INSERT, (
                (live.run_id, 0, kind, path, value)
                for kind, path, value in _checked_preview_rows(preview_entries)
            ))
            if preview_held:
                conn.executemany(_HELD_INSERT, (
                    (live.run_id, path, record)
                    for path, record in _checked_preview_rows(preview_held)
                ))


def _forget_live(run_id: str) -> None:
    with _LIVE_REGISTRY_LOCK:
        _LIVE.pop(run_id, None)


def _finish(live: _Live, state: str, error_code: str | None, outcome: dict[str, Any]) -> None:
    """Record the terminal before removing the live job."""
    try:
        _save_terminal(live, state, error_code, outcome)
    finally:
        with _LIVE_LOCK:
            _forget_live(live.run_id)


def stop_all(vault_root: Path, *, wait: float = SHUTDOWN_JOIN_SECONDS) -> bool:
    """Stop one vault's jobs at their next checkpoint and report whether all exited.

    One process can serve several vault runtimes, so a runtime stops only its own vault's jobs.
    """
    root = Path(vault_root).resolve()
    with _LIVE_LOCK, _LIVE_REGISTRY_LOCK:
        jobs = [live for live in _LIVE.values() if live.vault_root == root]
    for live in jobs:
        live.reason = live.reason or SHUTDOWN_CODE
        live.stop.set()
    deadline = time.monotonic() + wait
    for live in jobs:
        if live.thread is not None:
            live.thread.join(max(0.0, deadline - time.monotonic()))
    return all(live.thread is not None and not live.thread.is_alive() for live in jobs)


# --------------------------------------------------------------------------- leaf-side hooks


def active() -> bool:
    return _JOB.get() is not None


def current_run_id() -> str | None:
    live = _JOB.get()
    return live.run_id if live is not None else None


def is_live(run_id: str | None) -> bool:
    """Whether ``run_id`` names a job of this process that has not yet saved its terminal."""
    return run_id is not None and _registered_job(run_id) is not None


def holder_kind() -> str:
    """How a boundary hold names its holder to a blocked writer: a job's run or a command."""
    return "maintenance-job" if current_run_id() else "command"


def committed_paths() -> list[str]:
    """Paths the current job's chunks committed, for a leaf that settles derived state after a stop."""
    live = _JOB.get()
    return list(live.committed_paths) if live is not None else []


def raise_if_stopped() -> None:
    """Stop the job if cancel or shutdown was requested. In-process only, so it is safe inside a hold."""
    live = _JOB.get()
    if live is not None and live.stop.is_set():
        if live.reason == SHUTDOWN_CODE:
            raise JobStop(SHUTDOWN_CODE, INTERRUPTED)
        raise JobStop(CANCEL_CODE, CANCELLED)


def checkpoint(phase: str, done: int | None = None, total: int | None = None) -> None:
    """Stop if asked, fail under memory pressure, and publish progress. Call between units, outside a hold.

    ``total`` stays unknown (null) until the leaf passes it.
    """
    live = _JOB.get()
    if live is None:
        return
    raise_if_stopped()
    with _write(live.vault_root) as conn:
        row = conn.execute("SELECT cancel_requested FROM jobs WHERE run_id = ?", (live.run_id,)).fetchone()
        # A new phase starts its own count: the previous phase's counts never carry into it. The SET
        # expressions read the row as it was, so `phase IS ?` compares with the phase being left.
        conn.execute(
            "UPDATE jobs SET phase = ?, "
            "done = CASE WHEN phase IS ? THEN COALESCE(?, done) ELSE COALESCE(?, 0) END, "
            "total = CASE WHEN phase IS ? THEN COALESCE(?, total) ELSE ? END "
            "WHERE run_id = ? AND state = ?",
            (phase, phase, done, done, phase, total, total, live.run_id, RUNNING),
        )
    if row is not None and row["cancel_requested"]:
        # Another process (the CLI) asked; this process's own cancel set the event already.
        live.reason = live.reason or CANCEL_CODE
        live.stop.set()
        raise_if_stopped()
    _fail_under_pressure()


def _fail_under_pressure() -> None:
    from . import media_brakes

    if not media_brakes.enabled():
        return
    cell = media_brakes.read_cell()
    if media_brakes.pressure_exceeded(cell, media_brakes.settings(cell=cell)):
        raise JobStop(MEMORY_PRESSURE_CODE, FAILED)


def note(**fields: Any) -> None:
    """Add small leaf-specific fields to the job's receipt; a field named again replaces the earlier one."""
    live = _JOB.get()
    if live is None:
        return
    with _write(live.vault_root) as conn:
        row = conn.execute("SELECT notes FROM jobs WHERE run_id = ?", (live.run_id,)).fetchone()
        merged = {**(json.loads(row["notes"]) if row is not None and row["notes"] else {}), **fields}
        conn.execute("UPDATE jobs SET notes = ? WHERE run_id = ?", (_canonical(_bounded(merged)), live.run_id))


def note_operator_summary(**counts: int | None) -> None:
    note(**{_OPERATOR_SUMMARY: counts})


def record_paths(paths: Sequence[str], *, committed: bool) -> None:
    """Record pages a leaf wrote outside `commit_pages`, as one chunk, after its write ended.

    ``committed=False`` records a write that failed, so its outcome is unknown.
    """
    live = _JOB.get()
    if live is None or not paths:
        return
    live.chunks += 1
    _insert(live, live.chunks, _COMMITTED if committed else _PENDING, [(path, None) for path in paths])
    if committed:
        live.committed_paths.extend(paths)


def record_planned(items: Iterable[tuple[str, str | None]], *, kind: str = _PLANNED) -> None:
    """List entries in a preview's receipt, as `(path, what the plan does to it or why)`; `kind` says which list.

    Only a preview calls this, once per kind. The job keeps the entries until the preview ends well;
    outside a job it does nothing.
    """
    live = _JOB.get()
    if live is not None:
        live.planned.extend((kind, path, value) for path, value in items)


def _insert(live: _Live, chunk: int, kind: str, items: Sequence[tuple[str, str | None]]) -> dict[str, int]:
    """Add entries to the job's receipt; return the sequence number of each path."""
    with _write(live.vault_root) as conn:
        if live.operator and kind == _PENDING:
            _update_operator_totals(conn, live.run_id, pending=len(items))
        return {
            path: conn.execute(
                _ENTRY_INSERT,
                (live.run_id, chunk, kind, path, value),
            ).lastrowid
            for path, value in items
        }


def _update_operator_totals(
    conn: sqlite3.Connection, run_id: str, *, pending: int, committed: int = 0, skipped: int = 0,
) -> None:
    # Keep the counts in the same transaction as the entries so an interrupted run can still report them.
    row = conn.execute("SELECT notes FROM jobs WHERE run_id = ?", (run_id,)).fetchone()
    notes = json.loads(row["notes"])
    totals = notes[_OPERATOR_TOTALS]
    totals[_COMMITTED] += committed
    totals[_SKIPPED] += skipped
    totals[_UNKNOWN] += pending
    conn.execute("UPDATE jobs SET notes = ? WHERE run_id = ?", (_canonical(notes), run_id))


def _settle(
    live: _Live,
    intended: Mapping[str, int],
    committed: Mapping[str, str | None],
    skipped: Collection[str],
    unknown: Collection[str],
) -> None:
    """Turn a chunk's intent entries into what happened; an entry never attempted is dropped.

    ``unknown`` stay pending: a write that raised may have reached the disk.
    """
    with _write(live.vault_root) as conn:
        for path, seq in intended.items():
            if path in committed:
                conn.execute(
                    "UPDATE entries SET kind = ?, value = ? WHERE seq = ?", (_COMMITTED, committed[path], seq)
                )
            elif path in skipped:
                conn.execute("UPDATE entries SET kind = ? WHERE seq = ?", (_SKIPPED, seq))
            elif path not in unknown:
                conn.execute("DELETE FROM entries WHERE seq = ?", (seq,))
        if live.operator:
            window = set(intended)
            committed_paths = window.intersection(committed)
            skipped_paths = window.intersection(skipped).difference(committed_paths)
            still_unknown = window.intersection(unknown).difference(committed_paths, skipped_paths)
            _update_operator_totals(
                conn, live.run_id, pending=len(still_unknown) - len(intended),
                committed=len(committed_paths), skipped=len(skipped_paths),
            )


@contextmanager
def chunk_hold(
    vault_root: Path, operation: str, *, stoppable: bool = True, until: float | None = None
) -> Iterator[Any]:
    """Hold the mutation boundary for one chunk or one reconcile phase, waiting out a busy boundary for a bounded time.

    A busy boundary is another writer's turn, not a failure: the job checks for
    a stop between attempts and gives up only after ``BUSY_BUDGET_SECONDS``.
    ``stoppable=False`` is for settling work that a stop must not skip, such as
    rebuilding an index over chunks that already committed. Yields the boundary,
    which says how many writers wait for it (``waiter_count``). A hold that ends while a writer
    waits lets that writer take the boundary before this job asks again (``hand_over``), so a
    writer in another process, which no foreground mark makes the job yield to, is not outrun.
    ``until`` ends the wait at that monotonic time instead, for a request that is not a job.
    """
    from . import writer_lease

    deadline = time.monotonic() + BUSY_BUDGET_SECONDS if until is None else until
    with ExitStack() as stack:
        while True:
            if stoppable:
                raise_if_stopped()
            try:
                boundary = stack.enter_context(
                    writer_lease.active_manager().mutation_guard(
                        vault_root,
                        request_id=current_run_id() or writer_lease.active_mutation_request_id(),
                        operation=operation,
                        holder_kind=holder_kind(),
                    )
                )
                break
            except OpError as error:
                if error.code != "MUTATION_BUSY" or time.monotonic() >= deadline:
                    raise
        # The boundary may have been busy for the whole wait: a stop that arrived then ends the job unwritten.
        if stoppable:
            raise_if_stopped()
        yield boundary
    # Released now; a failed hold raised past this point and hands nothing over.
    boundary.hand_over()


_Held = TypeVar("_Held")


class HoldNotStarted(OpError):
    """An ``in_hold`` body refused before it wrote anything, because something that it needs is still
    in use. Like a busy boundary, the hold is another request's turn and is asked for again."""

    def __init__(self, message: str) -> None:
        super().__init__("COLLECTION_STORE_BUSY", message, "Retry shortly.")


def _store_server_to_visit(root: Path) -> Any | None:
    """The store server whose thread a hold of this vault visits, or ``None`` when the hold is this thread's."""
    from .collection_store import runtime as store_runtime
    from .vault_store import media as store_media

    return store_runtime._server(root) if store_media.off_store_thread(root) else None  # noqa: SLF001


def visits_store_thread(vault_root: Path) -> bool:
    """Whether ``in_hold`` run on this thread visits the store thread: a store-mode vault served by a service
    that this thread is not."""
    return _store_server_to_visit(Path(vault_root).resolve()) is not None


class HoldUnavailable(OpError):
    """``in_hold`` ran nothing of its body: the vault stayed busy for the whole wait.

    A retryable MUTATION_BUSY like any other. A job that has committed units of its own catches it
    to end with those, instead of waiting out the busy budget once more for each unit that is left.
    """


def in_hold(
    vault_root: Path, operation: str, body: Callable[[Any], _Held], *, stoppable: bool = True,
    until: float | None = None,
) -> _Held:
    """Run ``body(boundary)`` in one hold of the mutation boundary (``chunk_hold``); return its result.

    Only the store thread writes a store-mode vault's pages, and it serves one request at a time.
    A job's leaf runs on the job's own thread (``_beside_store_thread``), so in such a vault each
    hold visits the store thread as one request: every other request waits for one hold at most,
    never for the job. The store thread takes the boundary for the hold and never waits for it
    (``projector._holding_boundary``). A busy boundary, a writer that waits for it, or a store
    thread that did not take the hold in time is another request's turn: nothing of ``body`` ran,
    and this thread asks again for up to ``BUSY_BUDGET_SECONDS``, with a check for a stop each
    time. So is a body that raises ``HoldNotStarted``. ``body`` opens the connections that it uses,
    because a connection belongs to the thread that opened it. When the budget ends with ``body``
    never started, the busy refusal is raised as ``HoldUnavailable``; a refusal from ``body`` is not.
    ``until`` is a monotonic time that ends the wait instead of ``BUSY_BUDGET_SECONDS``: a request that
    is not a job stops asking when its own caller stops waiting.
    """
    root = Path(vault_root).resolve()
    server = _store_server_to_visit(root)
    if server is None:
        # File mode, the store thread itself, or a vault that no service serves: the hold is this thread's.
        began = False
        try:
            with chunk_hold(vault_root, operation, stoppable=stoppable, until=until) as boundary:
                began = True
                return body(boundary)
        except OpError as error:
            if began or error.code != "MUTATION_BUSY":
                raise
            raise HoldUnavailable(error.code, error.message, error.remediation, details=error.details) from error
    from . import mutation_lock, writer_lease
    from .vault_store import projector

    if mutation_lock.current_thread_holds_boundary():
        raise projector.HopUnderBoundary(
            f"{operation}: this thread holds a mutation boundary, which the store thread would wait for"
        )
    request_id = current_run_id() or writer_lease.active_mutation_request_id()
    kind = holder_kind()
    entered = False

    def unit() -> tuple[Any, _Held]:
        nonlocal entered
        with projector._holding_boundary(root, operation, holder_kind=kind, request_id=request_id) as boundary:
            entered = True
            # The hold may have waited for its turn: a stop that arrived then ends the job unwritten.
            if stoppable:
                raise_if_stopped()
            try:
                return boundary, body(boundary)
            except HoldNotStarted:
                # Nothing of ``body`` was written, so the store thread's retry below may ask again.
                entered = False
                raise

    try:
        boundary, result = _visit_store_thread(
            server, unit, started=lambda: entered, stoppable=stoppable, until=until
        )
    except OpError as error:
        if entered or error.code != "MUTATION_BUSY":
            raise
        raise HoldUnavailable(error.code, error.message, error.remediation, details=error.details) from error
    # Released on the store thread. A writer that still waits takes the boundary before the next hold.
    boundary.hand_over()
    return result


def _visit_store_thread(
    server: Any, unit: Callable[[], _Held], *, started: Callable[[], bool], stoppable: bool,
    wake_maintenance: bool = True, until: float | None = None,
) -> _Held:
    """Run ``unit`` on the store thread as one request; return its result.

    A busy boundary or a store thread that did not take ``unit`` in time is another request's
    turn: this thread asks again for up to ``BUSY_BUDGET_SECONDS``, with a check for a stop each
    time. Once ``started()`` says that ``unit`` began, its failure is its own and is never retried.
    """
    from . import mutation_lock
    from .collection_store.source_dependencies import request_execution, store_unit
    from .vault_store import media as store_media
    from .vault_store import projector

    deadline = time.monotonic() + BUSY_BUDGET_SECONDS if until is None else until
    while True:
        if stoppable:
            raise_if_stopped()
        try:
            # An accepted unit: the store thread takes it within the mutation timeout or refuses it
            # unrun, and once taken it runs to its end, however long this thread then waits.
            with request_execution(server):
                return store_unit(server, unit, wake_maintenance=wake_maintenance)
        except (projector.BoundaryBusy, OpError) as busy:
            if started() or (isinstance(busy, OpError) and busy.code != "COLLECTION_STORE_BUSY"):
                raise
            if time.monotonic() >= deadline:
                raise OpError(
                    "MUTATION_BUSY",
                    "other requests kept this vault's store busy for as long as the job could wait",
                    "Start the job again when the vault is less busy.",
                    details={
                        "status": "retryable",
                        "committed": False,
                        "retry_after_ms": mutation_lock.dynamic_retry_after_ms(None),
                    },
                ) from busy
        if stoppable:
            # Returns as BulkCancelled the moment the job is told to stop.
            foreground_priority.wait_for_retry(store_media.BUSY_POLL_SECONDS)
        else:
            time.sleep(store_media.BUSY_POLL_SECONDS)


def leaf_beside_store_thread(vault_root: Path) -> Any | None:
    """The store server beside whose thread this job's committing leaf runs, else ``None``.

    That leaf has no store writer bound (``_beside_store_thread``); a hold of it, on the store
    thread, has one.
    """
    from .collection_store.source_dependencies import request_server

    server = request_server()
    if _JOB.get() is None or server is None or server.thread is threading.current_thread():
        return None
    return server if server.root == Path(vault_root).resolve() else None


def on_store_thread(server: Any, check: Callable[[], _Held]) -> _Held:
    """Run ``check()`` on the store thread as one request of the leaf that runs beside it; return its result.

    For a check that only the store thread's bound writer can make. It takes no mutation boundary
    and writes nothing, so a busy store thread is always a turn to wait for.
    """
    return _visit_store_thread(server, check, started=lambda: False, stoppable=True, wake_maintenance=False)


def hold_is_spent(boundary: Any, started: float, slowest: float) -> bool:
    """Whether a hold that has run since `started` ends before its next batch of work.

    A writer waits for the boundary, a request waits for the store thread that runs this hold
    (``in_hold``), the job was told to stop, or the next batch, which takes as long as the slowest so
    far, would run past ``HOLD_SECONDS``. A hold always runs one batch first, so a job always progresses.
    """
    from .collection_store.source_dependencies import request_server

    live = _JOB.get()
    visited = request_server()
    return (
        boundary.waiter_count() > 0
        or (visited is not None and visited.thread is threading.current_thread() and visited.has_queued_requests())
        or (live is not None and live.stop.is_set())
        or time.monotonic() - started + slowest >= HOLD_SECONDS
    )


def apply_in_holds(
    vault_root: Path,
    operation: str,
    items: Sequence[Any],
    apply: Callable[[Sequence[Any]], bool | None],
    *,
    batch: int = BATCH_PAGES,
    phase: str | None = None,
) -> None:
    """Run `apply` over `items`, `batch` at a time, in short holds of the mutation boundary.

    For a phase whose work grows with the vault: one hold over every item kept the boundary for as long
    as the whole phase ran, and a writer that waited gave up after its bound. Each hold ends by
    `hold_is_spent`, and the job lets a waiting writer in before it takes the boundary again. `apply`
    reads again under the hold what it applies, as a phase does, and returns False to end the phase.
    """
    from . import foreground_priority

    position = 0

    def hold(boundary: Any) -> bool:
        """Apply batches until the hold is spent; False once `apply` ended the phase."""
        nonlocal position
        started = time.monotonic()
        slowest = 0.0
        while position < len(items):
            chunk = items[position : position + batch]
            began = time.monotonic()
            position += len(chunk)
            if apply(chunk) is False:
                return False
            slowest = max(slowest, time.monotonic() - began)
            if hold_is_spent(boundary, started, slowest):
                break
        return True

    while position < len(items):
        if phase is not None:
            checkpoint(phase, done=position, total=len(items))
        # A writer that queued behind the last hold takes its turn before this job takes the next.
        foreground_priority.yield_to_foreground()
        if not in_hold(vault_root, operation, hold):
            return
    if phase is not None:
        checkpoint(phase, done=position, total=len(items))


def commit_pages(
    vault_root: Path,
    operation: str,
    entries: Sequence[tuple[str, Path, str]],
    rewrite: Callable[[str, str], str],
    *,
    receipt_value: Callable[[str], str | None] | None = None,
    commit: Callable[[list[Any]], object] | None = None,
) -> tuple[list[str], list[str]]:
    """Rewrite a plan's pages in short holds of the mutation boundary; return `(committed, skipped)`.

    An entry is `(rel, path, content hash the plan was made from)`. Each hold is one chunk of at most
    `CHUNK_PAGES` pages that ends after `HOLD_SECONDS`, or as soon as a writer waits for the boundary,
    and the job lets that writer in before it takes the boundary again. Under a hold each page is read
    again: one that cannot be read, or whose hash moved, is skipped and never overwritten.
    `rewrite(rel, text)` gives a kept page's new text, and `receipt_value(rel)` what the receipt lists
    beside the page after `rewrite` ran (a minted ID). `commit` takes a batch's planned writes where
    the pages need a writer of their own (a media sidecar publishes through its catalog tuple); the
    default is the vault's atomic batch. A failed write may have reached the disk, so its pages stay
    `outcome_unknown` in the receipt and the failure is raised.
    """
    from . import foreground_priority

    committed: list[str] = []
    skipped: list[str] = []
    position = 0
    while position < len(entries):
        checkpoint("committing", done=position, total=len(entries))
        # A writer that queued behind the last hold takes its turn before this job takes the next.
        foreground_priority.yield_to_foreground()
        position += _commit_chunk(
            vault_root, operation, entries[position : position + CHUNK_PAGES], rewrite, receipt_value, committed, skipped,
            commit,
        )
    checkpoint("committing", done=position, total=len(entries))
    return committed, skipped


def _commit_chunk(
    vault_root: Path,
    operation: str,
    window: Sequence[tuple[str, Path, str]],
    rewrite: Callable[[str, str], str],
    receipt_value: Callable[[str], str | None] | None,
    committed: list[str],
    skipped: list[str],
    commit: Callable[[list[Any]], object] | None = None,
) -> int:
    """Write as many pages of `window` as one hold allows; return how many it reached.

    The window's pages are entered in the receipt as pending before the hold, outside the boundary,
    so a crash inside the hold leaves them `outcome_unknown`. They are settled after the hold.
    """
    live = _JOB.get()
    intended: dict[str, int] = {}
    if live is not None:
        live.chunks += 1
        intended = _insert(live, live.chunks, _PENDING, [(rel, None) for rel, _, _ in window])
    wrote: dict[str, str | None] = {}
    moved: list[str] = []
    unknown: list[str] = []
    failure: BaseException | None = None

    def hold(boundary: Any) -> int:
        nonlocal unknown
        reached = 0
        started = time.monotonic()
        slowest = 0.0
        while reached < len(window):
            batch = window[reached : reached + BATCH_PAGES]
            began = time.monotonic()
            unknown = [rel for rel, _, _ in batch]
            # One scope per batch: the write's index and graph fan-out asks for the vault's canonical path again and again.
            with state_paths.resolution_scope():
                _write_batch(vault_root, batch, rewrite, receipt_value, wrote, moved, commit)
            unknown = []
            reached += len(batch)
            slowest = max(slowest, time.monotonic() - began)
            if hold_is_spent(boundary, started, slowest):
                break
        return reached

    try:
        # A store-mode vault commits a page only on its store thread, so the whole hold runs there (`in_hold`).
        reached = in_hold(vault_root, operation, hold)
    except BaseException as error:
        failure = error
        raise
    finally:
        if live is not None:
            try:
                _settle(live, intended, wrote, moved, unknown)
            except Exception:
                if failure is None:
                    raise
    committed.extend(wrote)
    skipped.extend(moved)
    return reached


def _write_batch(
    vault_root: Path,
    batch: Sequence[tuple[str, Path, str]],
    rewrite: Callable[[str, str], str],
    receipt_value: Callable[[str], str | None] | None,
    wrote: dict[str, str | None],
    moved: list[str],
    commit: Callable[[list[Any]], object] | None = None,
) -> None:
    """Read each page of `batch` again under the hold, then write the unchanged ones in one atomic batch."""
    from . import vault

    writes: list[vault.PlannedWrite] = []
    kept: list[str] = []
    for rel, path, digest in batch:
        try:
            text, guard = vault.read_guarded_text(vault_root, path)
        except (OSError, UnicodeDecodeError, vault.PathGuardError):
            moved.append(rel)
            continue
        if vault.content_hash(text) != digest:
            moved.append(rel)
            continue
        kept.append(rel)
        writes.append(vault.PlannedWrite(path=path, content=rewrite(rel, text), guard=guard, expected_hash=digest))
    if writes:
        if commit is None:
            vault.batch_atomic_write(writes, vault_root=vault_root)
        else:
            commit(writes)
    for rel in kept:
        wrote[rel] = receipt_value(rel) if receipt_value is not None else None
    live = _JOB.get()
    if live is not None:
        live.committed_paths.extend(kept)
