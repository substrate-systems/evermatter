"""Request-bound collection admission and bounded, read-only SQL sessions."""

from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from .. import record_formats, request_budget
from .. import structured_collections as collections
from ..collection_store import connection, derived_rows, governance, reader_gate, typed_storage
from ..governance import membership
from ..governance.principal import effective_principal
from .errors import QueryError, RecordVisitLimit
from .wire import wire_bytes  # noqa: F401  (re-exported: callers import it from here)

_log = logging.getLogger(__name__)

#: Analytics sessions per store. Each holds a reader slot of the store's gate for up to the wall
#: backstop (`wall_backstop_ms`), so at most one runs at a time and an interactive reader always remains.
_ANALYTICS_GUARD = threading.Lock()
_ANALYTICS: dict[Path, int] = {}
_SQL_WORKERS: set[Path] = set()
MAX_ANALYTICS_SESSIONS = 1
_ADMISSION_SEAL = object()
_CURRENT_SESSION: ContextVar[ReadSession | None] = ContextVar("collection_query_session", default=None)
_MAX_DECODE_BYTES = 256 * 1024
#: Admitted row ids written to TEMP per statement; each statement step re-takes the GIL.
_ADMISSION_BATCH = 4096
#: The whole serialized v1 result, rows or groups (design §8).
MAX_RESULT_BYTES = 64 * 1024


_MIB = 1024 * 1024
#: Each execution profile's bounds, which are also the widest a caller may set (design §12).
#: ``timeout_ms`` is CPU time of the request's own thread (`Deadline`).
#: Analytics is explicit and synchronous: a whole-call deadline, no partial
#: aggregate and no continuation.
PROFILES = {
    "interactive": {"timeout_ms": 200, "max_row_visits": 100_000, "max_temp_bytes": 64 * _MIB,
                    "max_groups": 1000, "max_state_bytes": 8 * _MIB},
    "analytics": {"timeout_ms": 2000, "max_row_visits": 10_000_000, "max_temp_bytes": 256 * _MIB,
                  "max_groups": 1000, "max_state_bytes": 8 * _MIB},
    # The retained Records query (record_formats.query_collection), never a caller's choice: its load
    # target is a filtered page over 100,000 rows within 1 s, which a 200 ms budget cannot scan.
    "records": {"timeout_ms": 1000, "max_row_visits": 100_000, "max_temp_bytes": 64 * _MIB,
                "max_groups": 1000, "max_state_bytes": 8 * _MIB},
    # The agenda census (agenda_census), never a caller's choice: the records bounds with five times the CPU,
    # which also sets the wall bound, so a read near its row cap titles its slices on a loaded host.
    "census": {"timeout_ms": 5000, "max_row_visits": 100_000, "max_temp_bytes": 64 * _MIB,
               "max_groups": 1000, "max_state_bytes": 8 * _MIB},
    # The row link audit admits the source rows and pays once per distinct value in each field.
    "row_link_audit": {"timeout_ms": 10_000, "max_row_visits": 200_000, "max_temp_bytes": 64 * _MIB,
                       "max_groups": 1000, "max_state_bytes": 32 * _MIB},
}
#: The default wall-clock bound on any query deadline (`wall_backstop_ms`). The budget counts the request
#: thread's CPU, so time spent waiting for the GIL behind in-process background threads is not the query's
#: cost; this still bounds the waits that burn none of it, such as a lock held elsewhere. A served query
#: that waits behind background threads needs more wall time than CPU, so this is five times the Records CPU.
WALL_BACKSTOP_MS = 5000
#: The operator's override of `WALL_BACKSTOP_MS`, in whole milliseconds.
WALL_BACKSTOP_ENV = "EVERMATTER_QUERY_WALL_BACKSTOP_MS"
#: The longest override honoured. A store read holds its reader slot this long at most, and the edge's own
#: tool-call timeout is a minute, so a longer bound only keeps a slot after the caller has gone.
WALL_BACKSTOP_CEILING_MS = 60_000
#: The last raw override read and what it resolved to (None: refused), so a bad value warns once.
_WALL_RESOLVED: tuple[str, int | None] | None = None


def wall_backstop_ms() -> int:
    """The wall-clock bound on a query deadline: `WALL_BACKSTOP_ENV` when it is valid, else the default.

    The variable is read per call, as the request budget is. A value that is not a whole number of
    milliseconds between 1 and `WALL_BACKSTOP_CEILING_MS` logs one warning and leaves the default.
    """
    global _WALL_RESOLVED
    raw = os.environ.get(WALL_BACKSTOP_ENV)
    if raw is None or not raw.strip():
        return WALL_BACKSTOP_MS
    cached = _WALL_RESOLVED
    if cached is None or cached[0] != raw:
        text = raw.strip()
        value = int(text) if text.isascii() and text.isdigit() else None
        if value is None or not 1 <= value <= WALL_BACKSTOP_CEILING_MS:
            value = None
            _log.warning("%s=%r is not a whole number of milliseconds from 1 to %d; using the %d ms default",
                         WALL_BACKSTOP_ENV, raw, WALL_BACKSTOP_CEILING_MS, WALL_BACKSTOP_MS)
        cached = _WALL_RESOLVED = (raw, value)
    return WALL_BACKSTOP_MS if cached[1] is None else cached[1]

#: VM instructions between deadline checks inside one statement: about a millisecond of SQLite work.
#: Every check re-takes the GIL, which beside a busy thread costs milliseconds of its own.
_PROGRESS_PERIOD = 200_000
_DEADLINE: ContextVar[Deadline | None] = ContextVar("collection_query_deadline", default=None)


class Deadline:
    """One request's query time: the CPU its own thread spends, with a wall-clock backstop.

    The backstop is `wall_backstop_ms()`, or the CPU budget when that is longer, cut to what remains
    of the store request's checkpoint: a query never outlives the request that runs it.
    """

    __slots__ = ("cpu_ms", "wall_ms", "records_visits", "records", "summary_rows", "_thread", "_cpu", "_wall")

    def __init__(self, cpu_ms: int) -> None:
        from .. import request_budget

        wall_ms = max(wall_backstop_ms(), cpu_ms)
        checkpoint = request_budget.current_checkpoint()
        if checkpoint is not None:
            wall_ms = min(wall_ms, int(checkpoint.remaining() * 1000))
        self.cpu_ms, self.wall_ms = cpu_ms, wall_ms
        self.records_visits = 0
        # Whether this bounds a Records read, on whichever route runs it: the Records row-visit allowance then
        # applies to every row it visits (``records_deadline``).
        self.records = False
        # The rows of each summary collection whose whole count a summary release charged to this deadline. The
        # read's admission reuses that count once instead of charging the same rows again (design D11).
        self.summary_rows: dict[str, int] = {}
        self._thread = threading.get_ident()
        self._cpu, self._wall = time.thread_time(), time.monotonic()

    def elapsed_ms(self) -> float:
        """CPU milliseconds this deadline's thread has spent since it started."""
        return (time.thread_time() - self._cpu) * 1000

    def charge_cpu(self, ms: float) -> None:
        """Count CPU that a worker process spent for this call, which the thread's own clock does not see."""
        if math.isfinite(ms) and ms > 0:
            self._cpu -= ms / 1000

    def renew_cpu(self) -> None:
        """Start the CPU budget again for a proof that repeats the query's own checks. The wall-clock bound goes on."""
        self._cpu = time.thread_time()

    def release_checkpoint(self):
        """Keep release checks within the same deadline as the query that produced the result."""
        return _QueryCheckpoint(self, releasing=True)

    def admission_checkpoint(self):
        """Bound a snapshot read's admission and its coordinator samples to the read's own allowance."""
        return _QueryCheckpoint(self, releasing=False)

    def queued_checkpoint(self):
        """The allowance of an ordinary Records read that queues for the store thread.

        The read gets this profile's own allowance, which starts when the store thread takes it; until
        then the queue bounds its wait as it bounds any unchecked read.
        """
        return _QueryCheckpoint(self, releasing=False, queued=True)

    def remaining_record_visits(self, limit: int) -> int:
        return max(0, limit - self.records_visits)

    def charge_record_visits(self, count: int, limit: int) -> None:
        if count > self.remaining_record_visits(limit):
            raise RecordVisitLimit
        self.records_visits += count

    def limit_release_sql(self, conn: sqlite3.Connection) -> None:
        """Carry the query's CPU and wall limits into its fresh contributor read."""
        # A WAL snapshot needs no writer wait. A fixed busy timeout could outlast the query
        # when a second contributor statement starts near the wall deadline.
        conn.execute("PRAGMA busy_timeout=0")
        conn.set_progress_handler(lambda: int(self.expired() is not None), _PROGRESS_PERIOD)

    def wall_until(self) -> float:
        """The ``time.monotonic`` instant at which the wall-clock bound passes."""
        return self._wall + self.wall_ms / 1000

    def expired(self) -> QueryError | None:
        """The refusal naming the bound that has passed, or None while both hold."""
        if self.elapsed_ms() >= self.cpu_ms:
            return QueryError("QUERY_TIMEOUT", f"the query used its {self.cpu_ms} ms CPU budget")
        if (time.monotonic() - self._wall) * 1000 >= self.wall_ms:
            return QueryError("QUERY_TIMEOUT", f"the query passed its {self.wall_ms} ms wall-clock bound")
        return None


class WallDeadline(Deadline):
    """A `Deadline` that also ends at a wall-clock instant, for a request's optional reads.

    The instant bounds opening a reader and reading from it alike: a read that only waits (for a lock, for the GIL
    behind a busy thread) is cut as surely as one that spends CPU. `Deadline`'s own CPU budget and backstop still hold.
    """

    __slots__ = ("_until",)

    def __init__(self, seconds: float, cpu_ms: int) -> None:
        super().__init__(cpu_ms)
        self._until = time.monotonic() + max(0.0, seconds)

    def wall_until(self) -> float:
        return min(super().wall_until(), self._until)

    def expired(self) -> QueryError | None:
        found = super().expired()
        if found is not None:
            return found
        if time.monotonic() >= self._until:
            return QueryError("QUERY_TIMEOUT", "the read passed its wall-clock bound")
        return None

    def seconds_left(self) -> float:
        """Wall-clock seconds before the instant, for a read that holds no session (a file collection)."""
        return max(0.0, self._until - time.monotonic())


class _QueryCheckpoint(request_budget.ReadCheckpoint):
    waits_for_store_locks = True

    def __init__(self, query: Deadline, *, releasing: bool, queued: bool = False) -> None:
        budget = request_budget.RequestBudget(seconds=query.wall_ms / 1000, entry=query._wall)
        # A read on its own thread waits for the coordinator's slot within its allowance; a queued one never does.
        super().__init__(budget, bound_disclosure=releasing or queued, bound_store_reads=True,
                         wait_for_store_read_slot=releasing, wait_for_coordinator_slot=True, queued=queued,
                         leaves_at_deadline=queued)
        self._query = query
        self.starts_on_take = queued
        self.disclosure_committed = False

    def take(self) -> None:
        if self.starts_on_take:
            # On the store thread, so the CPU clock and wall bound are the taken read's own.
            records = self._query.records
            self._query = Deadline(self._query.cpu_ms)
            self._query.records = records
            self.budget = request_budget.RequestBudget(seconds=self._query.wall_ms / 1000, entry=self._query._wall)
            self.starts_on_take = False

    def __call__(self) -> None:
        if self.starts_on_take:
            return  # The queue bounds the wait before the take.
        super().__call__()
        query = (current_deadline() if self.queued else None) or self._query
        if threading.get_ident() == query._thread and query.elapsed_ms() >= query.cpu_ms:
            raise request_budget.ReadBudgetExhausted()

    def result_ready(self) -> None:
        if not self.disclosure_committed:
            super().result_ready()

    def worker_deadline(self) -> Deadline:
        return self._query


def current_queued_checkpoint() -> _QueryCheckpoint | None:
    """Return the receipt-aware allowance of an ordinary Records fallback."""
    check = request_budget.current_checkpoint()
    return check if isinstance(check, _QueryCheckpoint) and check.queued else None


def queued_worker_scope():
    """Bind the queued Records allowance to the store worker's CPU clock."""
    check = current_queued_checkpoint()
    return deadline_scope(check.worker_deadline()) if check is not None else nullcontext()


def records_deadline() -> Deadline | None:
    """The current deadline when it bounds a Records read on either route, else None."""
    found = current_deadline()
    return found if found is not None and found.records else None


def charge_queued_record_visits(count: int) -> None:
    """Charge a whole read's visits to the Records row-visit allowance, on the route that runs it."""
    if (deadline := records_deadline()) is not None:
        deadline.charge_record_visits(count, PROFILES["records"]["max_row_visits"])


def _larger_than_one_query() -> str:
    """What reads a collection whose rows pass one Records query's row visits."""
    from . import budget_advice

    return (f"This collection holds more rows than the {PROFILES['records']['max_row_visits']:,} that one Records query "
            'may read. A query {"version": 1} with group_by or aggregates can read them with "execution_profile": '
            f'"analytics". {budget_advice.wider_rows()}')


#: The way past a flat Records query that spent its time. It counts every match, so a lower limit saves little.
RECORDS_SPENT = ('A lower limit saves little, because this query also counts every match. Filter on a field that fewer rows '
                 'share, or, for a Records collection, send query {"version": 1, "select": ["<field>"], "page": {"limit": 20}}, '
                 "which reads one page at a time.")


def records_refusal(error: QueryError, deadline: Deadline, *,
                    rows_fit: bool | None = None) -> collections.CollectionError:
    """The refusal of a Records query that ``error`` stopped, the same on every route it takes.

    ``rows_fit`` says whether the collection's stored rows fit one query's row visits (None: unknown).
    """
    details = {"timeout_ms": deadline.cpu_ms, "wall_ms": deadline.wall_ms}
    if isinstance(error, RecordVisitLimit):
        # A busy store's routes visit every row whatever the filters, and charge release checks the idle
        # route does not. Only a collection whose rows fit can answer once the store is idle.
        details["max_row_visits"] = PROFILES["records"]["max_row_visits"]
        details["remediation"] = (
            "Retry once the collection store is not busy." if rows_fit
            else _larger_than_one_query() if rows_fit is False
            else "This query needs more row visits than one Records query may make."
        )
    elif error.code == "QUERY_TIMEOUT":
        details["remediation"] = RECORDS_SPENT
    return collections.CollectionError(error.code, f"the records query stopped: {error.message}", details)


def current_deadline() -> Deadline | None:
    """The deadline a request set on this thread with `deadline_scope`, or None."""
    found = _DEADLINE.get()
    return found if found is not None and found._thread == threading.get_ident() else None


@contextmanager
def deadline_scope(deadline: Deadline) -> Iterator[Deadline]:
    """Share one deadline among the reads of one request on this thread."""
    token = _DEADLINE.set(deadline)
    try:
        yield deadline
    finally:
        _DEADLINE.reset(token)


@dataclass(frozen=True, slots=True)
class QueryLimits:
    """One session's bounds: its profile's, or tighter ones a caller sets; never wider."""

    timeout_ms: int | None = None
    max_row_visits: int | None = None
    max_temp_bytes: int | None = None
    fetch_size: int = 128
    profile: str = "interactive"
    max_groups: int | None = None
    max_state_bytes: int | None = None

    def __post_init__(self):
        maxima = PROFILES.get(self.profile) if type(self.profile) is str else None
        if maxima is None:
            raise ValueError(f"profile must be one of {sorted(PROFILES)}")
        for name, maximum in (*maxima.items(), ("fetch_size", 128)):
            value = getattr(self, name)
            if value is None:
                object.__setattr__(self, name, maximum)
            elif type(value) is not int or not 0 < value <= maximum:
                raise ValueError(f"{name} must be a positive integer at most {maximum}")

    def bounds(self) -> dict[str, int]:
        """The bounds this session enforces, as reported with a reduction."""
        return {name: getattr(self, name) for name in PROFILES[self.profile]}


class _UncachedRelease(governance.ReleaseCache):
    """Reuse canonical point resolution without retaining per-row bases."""

    retain_points = False

    @staticmethod
    def _remember(cache, key, value, maximum):
        return value

    def scopes(self, subject, candidate):
        return tuple(sorted(membership.evaluate_metadata(subject.basis.subject, candidate)))


@dataclass(frozen=True, slots=True)
class AdmittedCollection:
    session: ReadSession
    collection_id: str
    fields: tuple[str, ...]
    visible_count: int | None
    input_key: Callable  # `governance.input_order` of the admitted manifest, over ``items`` columns
    membership_sql: str
    layout: typed_storage.Layout | None
    _seal: object
    items: str = "main.items"  # the relation standing for ``items``: the store's, or a derived file's

    def check(self) -> None:
        if self._seal is not _ADMISSION_SEAL or self.session._admitted.get(self.collection_id) is not self:
            raise QueryError("COLLECTION_NOT_FOUND")
        self.session.check()

    def __reduce__(self):
        raise TypeError("query admission is request-local")


@dataclass(frozen=True, slots=True)
class LookupAdmission:
    """A collection admitted for lookups by key: what the caller may see of it, and none of its rows."""

    collection_id: str
    manifest: collections.CollectionManifest  # the caller's visible manifest
    plan: object  # the caller's field plan (`collection_store.field_admission.FieldPlan`)
    uniform: bool  # whether every row is released whole, so no lookup needs a row decision
    source: derived_rows.RowSource
    layout: typed_storage.Layout | None
    basis: object = None  # the subject basis `_manifest` yields (manifest hash, type, declaration)


class ReadSession:
    def __init__(self, root, conn, limits, cancelled, deadline, *, temp_base: int, visit_summary_rows=True):
        self.connection = conn
        self.limits = limits
        # The temp store already holds the connection's own views (the store's governed and trusted views) when the
        # session opens; they are no query's cost, so the limit counts only what the session adds.
        self._temp_base = temp_base
        self.queued_records = limits.profile == "records" and current_queued_checkpoint() is not None
        self._visit_summary_rows = visit_summary_rows
        self._root = root
        self._cancelled = cancelled
        self._project_values = None
        self._principal = effective_principal()
        self._thread = threading.get_ident()
        self._deadline = deadline
        self._active = True
        self._failure = None
        self._authorization = None
        self._admitted = {}
        self._lookups = {}
        self._field_plans = {}
        # Per admitted collection: whether the caller's field plan reads every field of the full manifest.
        self._every_field = {}
        self._queries = {}
        self._cursors = set()
        self._estimated_visits = 0
        # Fields the projection can change; `project_with` is the only way to install one.
        self._projected_fields = frozenset()
        self._by_view = None
        self._by_view_read = False
        # The `record_governance.LinkText` that `route.run` shares among this session's link projectors,
        # related rows' included, so the reply lists every value shown as text and the reader is decided once.
        self.link_text = None
        self._attached = False  # whether the derived-rows file is attached read-only as ``derived``
        self._sources = {}
        self._derived_ids = set()

    def __reduce__(self):
        raise TypeError("query sessions are request-local")

    def read_collections(self) -> frozenset:
        """The collections this session has admitted, for rows or for lookups by key."""
        return frozenset(self._admitted) | frozenset(self._lookups)

    def derived_positions(self) -> dict[str, derived_rows.ReleasePosition]:
        """A derived member can advance without a new transaction in the main store."""
        return derived_rows.release_positions(self.connection, self.connection if self._attached else None,
                                              "derived", self._derived_ids)

    def project_with(self, project_values, *, fields) -> None:
        """Install the projection of ``fields`` that this session's own manifest calls for, before any query runs.

        ``project_values`` sees only the values of ``fields``, and only those come back from it; every
        other value passes as stored. A rollup, which never projects, and a base scan therefore agree
        on every field outside ``fields``, which is what the reduction planner relies on.
        """
        if self._project_values is not None or self._admitted or self._queries or self._estimated_visits:
            raise QueryError("QUERY_UNAVAILABLE", "a session's value projection is fixed before its first query")
        fields = frozenset(fields)

        def project(values):
            chosen = {name: value for name, value in values.items() if name in fields}
            if not chosen:
                return values
            projected = project_values(chosen)
            return {name: projected[name] if name in fields else value for name, value in values.items()
                    if name not in fields or name in projected}

        self._project_values = project
        self._projected_fields = fields

    @property
    def by_view(self):
        """How a restricted caller reads the values of stored rows (`egress.stored_values_by_view`), else None. Every
        session has it, so a new caller cannot print a row without it by leaving it out."""
        if not self._by_view_read:
            from ..governance import egress

            policy = None if self._authorization is None else self._authorization.policy
            self._by_view = egress.stored_values_by_view(self._root, policy=policy, rows=True)
            self._by_view_read = True
        return self._by_view

    def read_by_view(self, value):
        """`value`, a stored value or a map of them, as this caller reads it: with its unanswered references marked."""
        return value if self.by_view is None else self.by_view([value])[0]

    def check(self) -> None:
        if self._failure is not None:
            raise self._failure
        if (not self._active or _CURRENT_SESSION.get() is not self
                or threading.get_ident() != self._thread or effective_principal() != self._principal):
            raise QueryError("QUERY_CANCELLED")
        if self._cancelled is not None and self._cancelled():
            self._failure = QueryError("QUERY_CANCELLED")
        else:
            self._failure = self._deadline.expired()
        if self._failure is not None:
            raise self._failure

    def _progress(self):
        try:
            self.check()
        except QueryError as error:
            self._failure = error
            return 1
        return 0

    def _selected_fields(self, collection_id, fields):
        """Release only the requested dependencies from the admitted field plan."""
        plan = self._field_plans[collection_id]
        fields = frozenset(fields)
        selection = {name: tree for name, tree in plan.fields.items() if name in fields}
        if set(fields) - set(selection):
            raise QueryError("QUERY_FIELD_UNAVAILABLE")
        return selection

    def _selected_json_values(self, row_id, selection, *, max_bytes, check):
        """Read a blob for a row whose collection the caller already established in this snapshot."""
        from .selected_values import read_selected_tree

        # A blob handle needs the base table; ``items`` is a view, and the admitted row is current.
        with self.connection.blobopen("item_rows", "values_json", row_id, readonly=True) as blob:
            return read_selected_tree(blob, selection, max_bytes=max_bytes, check=check)

    def selected_values(self, row_id, layout, fields, *, max_bytes, check):
        """Selected top-level values of one admitted row under either encoding."""
        cid = layout.collection_id if layout is not None else self.connection.execute(
            "SELECT collection_id FROM items WHERE row_id=?", (row_id,)).fetchone()[0]
        fields = frozenset(fields)
        selection = self._selected_fields(cid, fields)

        if layout is None:
            return self._selected_json_values(row_id, selection, max_bytes=max_bytes, check=check)
        check()
        try:
            values = typed_storage.selected_current_values(self.connection, layout, row_id, selection,
                                                          max_bytes=max_bytes, check=check)
        except typed_storage.TypedStorageError as error:
            raise QueryError("QUERY_UNAVAILABLE") from error
        fields = frozenset(fields)
        selected = {name: value for name, value in values.items() if name in fields}
        if len(typed_storage.canonical_json(selected).encode()) > max_bytes:
            raise QueryError("QUERY_RESULT_TOO_LARGE")
        check()
        return selected

    def whole_values(self, row_id, layout, selection, *, max_bytes):
        """The named fields of a row of an older format, whose collection the caller proved to be released whole."""
        try:
            if layout is None:
                values = self._selected_json_values(row_id, selection, max_bytes=max_bytes, check=self.check)
            else:
                values = typed_storage.selected_current_values(self.connection, layout, row_id, selection,
                                                               max_bytes=max_bytes, check=self.check)
        except typed_storage.TypedStorageError as error:
            raise QueryError("QUERY_UNAVAILABLE") from error
        if wire_bytes(values) > max_bytes:
            raise QueryError("QUERY_RESULT_TOO_LARGE")
        return values

    def _temp_bytes(self) -> int:
        pages = self.connection.execute("PRAGMA temp.page_count").fetchone()[0]
        size = self.connection.execute("PRAGMA temp.page_size").fetchone()[0]
        return pages * size

    def check_temp(self) -> None:
        self.check()
        if self._temp_bytes() - self._temp_base > self.limits.max_temp_bytes:
            raise QueryError("QUERY_COST_LIMIT")

    def fetch(self, cursor: sqlite3.Cursor) -> Iterator[list[tuple]]:
        self._cursors.add(cursor)
        try:
            while True:
                self.check()
                # Keep payload batches below the general 128-row ceiling;
                # Python strings and decoded containers also consume memory.
                batch = cursor.fetchmany(min(self.limits.fetch_size, 16))
                if not batch:
                    return
                yield batch
        finally:
            self._cursors.discard(cursor)
            if self._active:
                cursor.close()

    def row_source(self, collection_id: str) -> derived_rows.RowSource:
        """Where this session reads a collection's rows; a derived one refuses while its rows rebuild."""
        found = self._sources.get(collection_id)
        if found is None:
            try:
                if derived_rows.is_derived(self.connection, collection_id):
                    # Witness before the lookup: a refusal while rows rebuild shapes the reply too (an unknown
                    # count), and the rebuild can finish without a store commit. An empty derived collection
                    # read from STORE can also gain its first member that way.
                    self._derived_ids.add(collection_id)
                    found = derived_rows.row_source(self.connection, collection_id, attached=self._attached)
                else:
                    found = derived_rows.STORE
            except derived_rows.Rebuilding as error:
                if not error.recorded:
                    raise QueryError("QUERY_BUSY", "this derived collection's rows are settling; retry shortly") \
                        from error
                raise QueryError(derived_rows.QUERY_REBUILDING, "this derived collection's rows are rebuilding "
                                 "from its import log", progress=error.progress) from error
            self._sources[collection_id] = found
        return found

    def admit(self, collection_id: str) -> AdmittedCollection:
        self.check()
        if collection_id in self._admitted:
            result = self._admitted[collection_id]
            return result
        paid = None  # the rows that this admission's own summary release charged, which it then reuses
        if self.limits.profile == "records":
            # A count left by an earlier release, such as one on a superseded snapshot, pays for nothing here.
            self._deadline.summary_rows.pop(collection_id, None)
        try:
            with self._manifest(
                collection_id, visit_rows=self._visit_summary_rows and not self.queued_records,
            ) as (manifest, _, uniform):
                fields = tuple(manifest.schema.fields)
                grammar = record_formats.log_grammar_tokens(manifest)
                if grammar is not None and grammar.note_field is not None and grammar.note_field not in fields:
                    fields += (grammar.note_field,)
                order = governance.input_order(manifest)
                source = self.row_source(collection_id)
                if source is not derived_rows.STORE and not uniform:
                    raise QueryError("QUERY_UNAVAILABLE", "a derived collection's rows are released whole or not at all")
                if not self._visit_summary_rows or self.queued_records:
                    if not uniform:
                        raise QueryError("QUERY_UNAVAILABLE")
                    # The bounded Records scan charges its batches and computes the total itself.
                    count, predicate = None, "1"
                elif uniform:
                    paid = (self._deadline.summary_rows.pop(collection_id, None)
                            if self.limits.profile == "records" else None)
                    count = paid if paid is not None else self.connection.execute(
                        f"SELECT count(*) FROM (SELECT 1 FROM {source.items} WHERE collection_id=? LIMIT ?)",
                        (collection_id, self._visits_remaining() + 1),
                    ).fetchone()[0]
                    predicate = "1"
                else:
                    self.connection.execute("CREATE TEMP TABLE IF NOT EXISTS query_admitted(row_id INTEGER PRIMARY KEY)")
                    count = self.write_released(collection_id, "query_admitted", self._visits_remaining())
                    predicate = "EXISTS (SELECT 1 FROM temp.query_admitted AS admitted WHERE admitted.row_id=i.row_id)"
                if count is not None and paid is None:
                    self.charge_visits(count)
                elif count is not None:
                    self._estimated_visits += count  # a reduction bounds its own visits by this session's count
                self.check_temp()
                layout = source.layout or self.typed_layout(collection_id)
                result = AdmittedCollection(self, collection_id, fields, count, order, predicate, layout,
                                            _ADMISSION_SEAL, source.items)
                self._admitted[collection_id] = result
                return result
        except (ValueError, TypeError, StopIteration, collections.CollectionError) as error:
            raise QueryError("COLLECTION_NOT_FOUND") from error

    def write_released(self, collection_id: str, table: str, most: int) -> int:
        """Write the id of every row that this session releases into a TEMP table; more than ``most`` rows refuse."""
        released = self._authorization.released_versions(collection_id, visit=self.check)
        if len(released) > most:
            raise QueryError("QUERY_COST_LIMIT")
        for offset in range(0, len(released), _ADMISSION_BATCH):
            batch = json.dumps([row_id for row_id, _version in released[offset:offset + _ADMISSION_BATCH]])
            self.connection.execute(f"INSERT INTO temp.{table} SELECT value FROM json_each(?)", (batch,))
            self.check_temp()
        return len(released)

    def admit_lookup(self, collection_id: str, *, visit_rows: bool = True) -> LookupAdmission:
        """Admit a collection for lookups by key, under the decision `admit` makes and without counting its rows.

        A lookup pays for itself through `charge_visits`. A collection that does not exist and one the
        caller may not read raise the same COLLECTION_NOT_FOUND. ``visit_rows=False`` proves a summary
        collection uniform only where one decision covers every row, and never streams its rows to prove
        it: a reader that decides each row it reads then pays for those rows, not for the collection.
        A lookup admitted either way stays for the session, as a non-uniform one only costs row decisions.
        """
        self.check()
        found = self._lookups.get(collection_id)
        if found is None:
            with self._manifest(collection_id, visit_rows=visit_rows) as (manifest, basis, uniform):
                plan = self._field_plans[collection_id]
            source = self.row_source(collection_id)
            layout = source.layout or self.typed_layout(collection_id)
            found = self._lookups[collection_id] = LookupAdmission(
                collection_id, manifest, plan, uniform, source, layout, basis)
        return found

    def charge_visits(self, count: int) -> None:
        """Count row visits against this session's bound; the visit that passes the bound is refused."""
        self.check()
        if self.limits.profile == "records":
            self._deadline.charge_record_visits(count, self.limits.max_row_visits)
        elif count > self._visits_remaining():
            raise QueryError("QUERY_COST_LIMIT")
        self._estimated_visits += count

    def _visits_remaining(self) -> int:
        if self.limits.profile == "records":
            return self._deadline.remaining_record_visits(self.limits.max_row_visits)
        return max(0, self.limits.max_row_visits - self._estimated_visits)

    def reads_every_field(self, collection_id: str) -> bool:
        """Whether the caller's field plan for an admitted collection withholds no field of its full manifest."""
        return self._every_field.get(collection_id, False)

    def full_fields(self, collection_id: str):
        """The declared fields of an admitted collection whose field plan withholds none; None otherwise."""
        plan = self._field_plans.get(collection_id)
        return plan.manifest.schema.fields if plan is not None and self.reads_every_field(collection_id) else None

    def holds_records(self, collection_id: str) -> bool:
        """Whether an admitted collection is a Records one; Planning collections share the query engine."""
        plan = self._field_plans.get(collection_id)
        return plan is not None and plan.manifest.semantic_profile == "records"

    def owns(self, collection_id: str) -> bool:
        """Whether the caller reads an admitted collection as its owner, so that its row ids name the stored version."""
        plan = self._field_plans.get(collection_id)
        return plan is not None and plan.owner

    @property
    def vault_root(self) -> Path:
        return self._root

    @property
    def authorization(self):
        """The session's read authorization, for a release decision a reader makes beside the engine's own."""
        return self._authorization

    def lookup_values(self, collection_id: str, row_id: int, fields) -> dict:
        """The named top-level values of one row of a collection admitted for lookup, under its field plan."""
        found = self._lookups.get(collection_id)
        if found is None:
            raise QueryError("COLLECTION_NOT_FOUND")
        return self.selected_values(row_id, found.layout, fields,
                                    max_bytes=min(_MAX_DECODE_BYTES, self.limits.max_temp_bytes), check=self.check)

    def typed_layout(self, collection_id) -> typed_storage.Layout | None:
        """The published typed layout of an admitted collection, or None for json-v1."""
        try:
            if typed_storage.collection_encoding(self.connection, collection_id) == typed_storage.JSON_V1:
                return None
            return typed_storage.require_layout(self.connection, collection_id)
        except typed_storage.TypedStorageError as error:
            raise QueryError("QUERY_UNAVAILABLE") from error

    @contextmanager
    def _manifest(self, collection_id, *, visit_rows=True):
        operation = self._authorization
        try:
            with closing(operation.iter_subjects(collection_id, include_held=False, query_order=True,
                         batch_size=min(self.limits.fetch_size, 16))) as subjects:
                subject = next(subjects)
                operation._load_grants()
                self.check()
                if operation.decision(subject).level < 6:
                    raise QueryError("COLLECTION_NOT_FOUND")
                row = self.connection.execute(
                    "SELECT manifest_text FROM collection_manifests WHERE collection_id=? AND manifest_version=?",
                    (collection_id, subject.basis.manifest_version),
                ).fetchone()
                manifest = collections.parse_manifest_bytes(self._root, subject.basis.subject.path, row[0].encode())
                if manifest.collection_id != collection_id or manifest.manifest_version.hash != subject.basis.manifest_hash:
                    raise QueryError("COLLECTION_NOT_FOUND")
                plan = operation.field_plan(manifest)
                self._field_plans[collection_id] = plan
                self._every_field[collection_id] = plan.holds_every_field(manifest)
                manifest = plan.manifest
                # An admitted manifest proves uniformity only without any
                # row-varying policy, grant, exclusion or session context, or
                # for a summary collection by its one representative decision.
                uniform = operation.uniform_release() or _summary_released(
                    operation, collection_id, check=self.check, visit_rows=visit_rows)
                yield manifest, subject.basis, uniform
        except (ValueError, TypeError, StopIteration, collections.CollectionError) as error:
            raise QueryError("COLLECTION_NOT_FOUND") from error

    def admit_query(self, query, *, as_of: str):
        from .typed_rows import admit_query

        return admit_query(self, query, as_of=as_of)

    def reduce(self, query, *, as_of: str | None = None) -> dict:
        """Run one page of a grouped reduction under this session's profile, or refuse."""
        from .reductions import reduce

        return reduce(self, query, as_of=as_of)


def _summary_released(operation, collection_id: str, *, check, visit_rows: bool = True) -> bool:
    """Whether every row of a summary collection is released, decided without row subjects.

    Past the summary release bound the typed limit is the answer, not a longer
    admission stream over the same row decisions. ``visit_rows=False`` answers False
    where only that stream could prove it.
    """
    try:
        if not visit_rows:
            return operation.summary_uniform(collection_id)
        release = operation.summary_release(collection_id, check=check)
    except collections.CollectionError as error:
        if error.code == governance.RELEASE_LIMIT:
            raise QueryError(error.code, "summary rows vary by row-level policy past the bound") from error
        raise
    return release is not None and release.complete


@dataclass(frozen=True, slots=True)
class QuerySnapshot:
    target: Path
    profile: str
    connection: sqlite3.Connection
    attached: bool
    held_temp_bytes: int


def _sqlite_refusal(error: sqlite3.Error) -> QueryError:
    code = getattr(error, "sqlite_errorcode", 0) & 255
    if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return QueryError("QUERY_BUSY")
    if code in (sqlite3.SQLITE_FULL, sqlite3.SQLITE_TOOBIG, sqlite3.SQLITE_NOMEM):
        return QueryError("QUERY_COST_LIMIT")
    return QueryError("QUERY_UNAVAILABLE")


@contextmanager
def query_snapshot(
    store_path: Path, *, limits: QueryLimits, deadline: Deadline | None = None, wait_for_lock: bool = True,
    leave_free: int = 0, gate_until: float | None = None, worker_scope: ExitStack | None = None,
) -> Iterator[QuerySnapshot]:
    """Own one slot of the store's reader gate and a transaction on a read-only main database.

    Inside a store read the reader is charged to that read's slot (`reader_gate.current`), which takes no second
    one. Any other caller is a short internal reader: it takes a free slot at once or is refused, and
    ``leave_free`` slots stay free for others (the gate takes the slot only while that many remain after it).
    It never waits for a slot. While the gate is closed for the WAL copy or an adoption's
    installation, it waits for the gate to reopen until ``gate_until`` or, without it, its
    ``deadline``'s wall bound (``ReaderGate.take_reserve``).
    """
    target = Path(store_path).resolve()
    analytics = limits.profile == "analytics"
    held = reader_gate.current()
    if gate_until is None and deadline is not None:
        gate_until = deadline.wall_until()
    slot = held or reader_gate.gate_for(target).take_reserve(leave_free=leave_free, until=gate_until)
    if slot is None:
        if gate_until is not None and time.monotonic() >= gate_until:
            # A reader whose own bound has passed gets no slot: its refusal names that bound.
            raise (deadline.expired() if deadline is not None else None) or QueryError(
                "QUERY_TIMEOUT", "the read passed its wall-clock bound before a reader slot")
        raise QueryError("QUERY_BUSY", "the store's query readers are in use; retry shortly")
    try:
        with ExitStack() as opened:
            # SQL releases its copy reader before execution. Its permits must last until the child exits.
            permits = opened if worker_scope is None else worker_scope
            with _ANALYTICS_GUARD:
                if (analytics and _ANALYTICS.get(target, 0) >= MAX_ANALYTICS_SESSIONS
                        or worker_scope is not None and target in _SQL_WORKERS):
                    raise QueryError("QUERY_BUSY", "the store's query readers are in use; retry shortly")
                if analytics:
                    _ANALYTICS[target] = _ANALYTICS.get(target, 0) + 1
                if worker_scope is not None:
                    _SQL_WORKERS.add(target)
                if analytics or worker_scope is not None:
                    permits.callback(_release_permits, target, analytics, worker_scope is not None)
            try:
                conn = opened.enter_context(closing(connection.open_query_reader(
                    target, busy_timeout_ms=limits.timeout_ms if wait_for_lock and deadline is None else 0,
                )))
                if deadline is not None:
                    deadline.limit_release_sql(conn)
                conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1024 * 1024)
                attached = derived_rows.attach(conn, target)
                page_size = conn.execute("PRAGMA temp.page_size").fetchone()[0]
                # The connection's own temp views already hold pages; the budget is what a query may add to them.
                held_pages = conn.execute("PRAGMA temp.page_count").fetchone()[0]
                conn.execute(f"PRAGMA temp.max_page_count={held_pages + max(1, limits.max_temp_bytes // page_size)}")
                conn.execute("BEGIN")
                held_temp_bytes = held_pages * page_size
            except sqlite3.Error as error:
                raise _sqlite_refusal(error) from error
            except (connection.CollectionStoreError, connection.CollectionStoreUnavailable) as error:
                raise QueryError("QUERY_UNAVAILABLE") from error
            yield QuerySnapshot(target, limits.profile, conn, attached, held_temp_bytes)
    finally:
        if held is None:
            slot.release()


def _release_permits(target: Path, analytics: bool, sql: bool) -> None:
    with _ANALYTICS_GUARD:
        if sql:
            _SQL_WORKERS.remove(target)
        if analytics:
            _ANALYTICS[target] -= 1
            if not _ANALYTICS[target]:
                del _ANALYTICS[target]


class SharedSnapshot:
    """One reader slot, snapshot and deadline for the optional reads of one request, opened by the first of them.

    Recall's blocks read the store one after another; each asks `session` for its own admission over this snapshot,
    so the request holds one slot however many blocks read. The slot is taken only while ``leave_free`` readers stay
    free for the caller's own queries, and the deadline that bounds opening and reading is shared. A refusal to open
    is remembered, so a later block reports the same refusal without asking the store again. Close it when the
    request ends; nothing is opened before the first read, so a request that reads nothing costs nothing.

    Every engine query (`ReadSession.admit_query`) of the request must run inside one `session`: a query's temporary
    tables are named by its ordinal within its session, and ending a session does not drop them, so a second session
    that admits a query on the same snapshot would meet the first one's tables.
    """

    def __init__(self, store_path: Path, *, limits: QueryLimits, deadline: Deadline, leave_free: int = 1,
                 by_view=None) -> None:
        self._store, self._limits, self.deadline, self._leave_free = Path(store_path), limits, deadline, leave_free
        self._stack = ExitStack()
        self._snapshot: QuerySnapshot | None = None
        self._refusal: QueryError | None = None
        self._by_view = by_view  # A restricted caller's reader that the request made ready before the deadline began.

    def __enter__(self) -> SharedSnapshot:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._stack.close()

    def _open(self) -> QuerySnapshot:
        if self._refusal is not None:
            raise self._refusal
        if self._snapshot is None:
            try:
                self._snapshot = self._stack.enter_context(query_snapshot(
                    self._store, limits=self._limits, deadline=self.deadline, leave_free=self._leave_free))
            except QueryError as error:
                self._refusal = error
                raise
        return self._snapshot

    @contextmanager
    def session(self, root: Path) -> Iterator[ReadSession]:
        """A read session over the shared snapshot, bound to the shared deadline."""
        with read_session(root, self._store, limits=self._limits, deadline=self.deadline,
                          snapshot=self._open()) as session:
            if self._by_view is not None and self._by_view.policy == session._authorization.policy:
                session._by_view, session._by_view_read = self._by_view, True
            yield session


@contextmanager
def read_session(root: Path, store_path: Path, *, limits: QueryLimits | None = None,
                 cancelled: Callable[[], bool] | None = None, deadline: Deadline | None = None,
                 snapshot: QuerySnapshot | None = None, worker_scope: ExitStack | None = None) -> Iterator[ReadSession]:
    """Own a query evaluator and admission on a fresh or already open snapshot."""
    limits = limits or QueryLimits()
    deadline = deadline or Deadline(limits.timeout_ms)
    if snapshot is not None and (snapshot.target != Path(store_path).resolve() or snapshot.profile != limits.profile):
        raise QueryError("QUERY_UNAVAILABLE", "the read snapshot belongs to a different query")
    reader = (query_snapshot(store_path, limits=limits, gate_until=deadline.wall_until(),
                             worker_scope=worker_scope) if snapshot is None
              else nullcontext(snapshot))
    with reader as active:
        conn = active.connection
        session = ReadSession(Path(root), conn, limits, cancelled, deadline, temp_base=active.held_temp_bytes,
                              visit_summary_rows=snapshot is None)
        session._attached = active.attached
        token = _CURRENT_SESSION.set(session)
        conn.set_progress_handler(session._progress, _PROGRESS_PERIOD)
        try:
            session.check()
            session._authorization = governance.OperationAuthorization(
                Path(root), conn, mutation=False, cache=_UncachedRelease(conn),
            )
            session.check()
            yield session
            session.check_temp()
        except sqlite3.Error as error:
            session.check()
            raise _sqlite_refusal(error) from error
        except (connection.CollectionStoreError, connection.CollectionStoreUnavailable) as error:
            raise QueryError("QUERY_UNAVAILABLE") from error
        finally:
            conn.set_progress_handler(None, 0)
            session._active = False
            session._admitted.clear()
            session._queries.clear()
            for cursor in session._cursors:
                cursor.close()
            try:
                if session._authorization is not None:
                    session._authorization.close()
            finally:
                _CURRENT_SESSION.reset(token)
