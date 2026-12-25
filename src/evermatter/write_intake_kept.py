"""Kept saves: the input of a refused covered save, held in the intake until it is applied or dismissed.

A covered save (`operation_entries.Custody`) that the service refuses after authorization keeps its
arguments as one `kept` row in the intake store, so the content never lives only in the agent's
context. Identical refusals from one caller scope share a row (scope, command, argument digest).
Rows that keep content carry the kept-custody mark: they count in the kept caps, per scope and per
cell, and charge nothing to the queue's admission totals (`write_intake_capacity`).

The kept write has its own bound, so a slow store costs a refused save about that long: on a miss
the reply says `kept: unavailable` and the miss is counted. Creating the store runs outside that bound
(`_create_store`): once per vault, and again where a creation was cut short.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import context_refs

if TYPE_CHECKING:
    from .write_intake_pins import Pinning

log = logging.getLogger(__name__)

KEPT = "kept"
REDEEMING = "redeeming"
#: The refusal of a save whose commit nobody can prove or disprove (`writer_lease._mutation_outcome_unknown_error`).
OUTCOME_UNKNOWN = "MUTATION_OUTCOME_UNKNOWN"
#: The states a kept row moves through before it is applied, failed or dismissed.
KEPT_STATES = (KEPT, REDEEMING)
#: A reply that named the row leaves it out of the notice for the implicit retry window.
GRACE_SECONDS = 600.0
#: The kept write's own wait, inside the write budget; a miss answers `kept: unavailable`.
WRITE_BOUND_SECONDS = 0.2
#: The same wait for a refusal, whose input is lost on a miss. A busy answer keeps the short one: its sender sends the
#: same save again.
REFUSED_BOUND_SECONDS = 5.0
#: The target key's read takes at most this share of the kept write's bound, so a slow collection
#: read leaves the row without its key and never delays the busy answer.
_KEY_SHARE = 0.5
#: The schema version of the kept indexes and totals. An older store is upgraded and recounted.
FORMULA_VERSION = 6
#: The index of a failed queued save's exact target key, which a later save of that target looks up (`failure_target`).
FAILED_TARGET_INDEX = "intake_failed_target"
#: The count of failed queued saves per scope that a later save of their target answered. Triggers keep it, so the
#: block reads one row per scope whatever the backlog.
LATER_COUNTS = "intake_later_counts"
#: The wait for a failed save's target key, on the drainer's thread after the replay. A read that needs longer leaves
#: the failure unkeyed, listed as not confirmed.
_FAILURE_KEY_SECONDS = 1.0
#: The cell totals' key in the kept totals table. No recorded scope takes it: a scope is a JSON array, the legacy
#: scope "" or the invalid marker (`write_intake_access.recorded_scope`).
_CELL = "*"

#: How the stored call is spelled: the typed tool's wire arguments, or the grouped command's.
ArgumentForm = Literal["wire", "leaf"]
#: Why an input was not kept; the reply names it.
NotKept = Literal["scope_rows", "scope_bytes", "cell_rows", "cell_bytes", "too_large", "unavailable"]

_COLUMNS = (
    ("argument_form", "TEXT"),
    ("argument_digest", "TEXT"),
    ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
    ("scope", "TEXT"),
    ("target_collection", "TEXT"),
    ("target_item", "TEXT"),
    ("claim_key", "TEXT"),
    ("write_attempt", "TEXT"),
    ("redeem_key", "TEXT"),
    ("owner_attempt", "TEXT"),
    ("owner_phase", "TEXT"),
    ("superseded_at", "REAL"),
    ("told_at", "REAL"),
    ("file_states", "TEXT"),
    ("pinned_bytes", "INTEGER NOT NULL DEFAULT 0"),
    ("kept_custody", "INTEGER NOT NULL DEFAULT 0"),
    ("resolved_target", "TEXT"),
    ("resolved_guard", "TEXT"),
    # The override a redeem leaves to fill with the row's current id, or `NO_REDEEM`
    # (`Capture.filled`), so a reply names it without reading the stored arguments.
    ("redeem_fill", "TEXT"),
    # The decision an agent prepared for the person to confirm (`write_intake_settle`).
    ("prepared_decision", "TEXT"),
    # When the row's grace ends for a link that it names and never staged (`drop_links`).
    ("links_until", "REAL"),
    # The digest of the row's own call, so that the same call sent again and landed closes the row:
    # `_failed_by_call` reads it on queued failures, and `keep` writes it on every kept row so the target
    # supersession can tell a resend of the row's own call from a different save of its target even after a
    # cap dropped the input (`_settle_resend`). It is not `argument_digest`, which marks a row that holds its
    # input for a redeem. A kept write adds the column to a store that predates it.
    ("resend_digest", "TEXT"),
    # Whether a save whose outcome is unknown is read-first (1 or 0), and the time from which its hold window counts
    # (OpenSpec settle-unknown-save-outcomes, decision 3). Null on a row that an earlier release left: the sweep
    # classifies it (`write_intake_unknown`).
    ("read_first", "INTEGER"),
    ("read_first_at", "REAL"),
    # When a claim of a queued unknown save was found final, so the claim step reads it no more (decision 5).
    ("claim_read_at", "REAL"),
    # The claim that the same call takes when it is sent again (`writer_lease._claim_name`). A landing under
    # it closes the row even when the landed call itself could not (`settle_landed`). `claim_key` is another thing:
    # it names the claim that the row's own attempt left behind.
    ("resend_claim", "TEXT"),
)
#: The columns that a kept write may name and a store from an older release lacks; each kept write adds them.
_LATE_COLUMNS = ("resend_digest", "read_first", "read_first_at", "claim_read_at", "resend_claim")
#: The unknown saves that no pass has classified yet (decision 5): an earlier release left them.
UNCLASSIFIED_INDEX = "intake_unclassified"
#: The index of the claim an open receipt names, on the column that only such a receipt adds.
REPLAY_KEY_INDEX = ("CREATE INDEX IF NOT EXISTS intake_replay_key ON intake(replay_key) "
                    "WHERE replay_key IS NOT NULL")


def _add_late_columns(conn: sqlite3.Connection) -> None:
    """Add the columns of `_LATE_COLUMNS` that a store lacks, in the caller's write transaction."""
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    declared = dict(_COLUMNS)
    for name in _LATE_COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE intake ADD COLUMN {name} {declared[name]}")
    if "read_first" not in present:
        _install_unclassified(conn)


def unknown_columns(conn: sqlite3.Connection, row: str = "intake") -> str:
    """The read-first columns of a row read, ending with ", ". A store that has not taken them yet reads every
    unknown save as read-first and unmarked (OpenSpec settle-unknown-save-outcomes, decision 3).

    The read-first index arrives in the transaction that adds the columns, so one schema point read tells.
    """
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                    (UNCLASSIFIED_INDEX,)).fetchone() is None:
        return "1 AS read_first, NULL AS read_first_at, NULL AS claim_read_at, NULL AS read_first_mark, "
    return (f"{row}.read_first IS NOT 0 AS read_first, {row}.read_first_at AS read_first_at, "
            f"{row}.claim_read_at AS claim_read_at, {row}.read_first AS read_first_mark, ")


def _install_unclassified(conn: sqlite3.Connection) -> None:
    from .write_intake_access import unresolved_effect_sql

    conn.execute(f"CREATE INDEX IF NOT EXISTS {UNCLASSIFIED_INDEX} ON intake(seq) "
                 f"WHERE {unresolved_effect_sql()} AND read_first IS NULL")


#: The columns whose change moves a row's kept charge; SQLite runs `AFTER UPDATE OF` only for these.
CHARGE_COLUMNS = ("seq", "state", "scope", "arguments", "kept_custody", "superseded_at", "pinned_bytes")  # nosemgrep: ep-word-set -- intake column names, fixed by this schema.


@dataclass(frozen=True, slots=True)
class Limits:
    scope_rows: int
    scope_bytes: int
    cell_rows: int
    cell_bytes: int

    @classmethod
    def configured(cls) -> Limits:
        def read(name: str, default: int) -> int:
            try:
                value = int(os.environ.get(name, ""))
            except ValueError:
                return default
            return value if value > 0 else default

        mib = 1024 * 1024
        return cls(
            scope_rows=read("EVERMATTER_KEPT_WRITE_MAX_ROWS", 64),
            scope_bytes=read("EVERMATTER_KEPT_WRITE_MAX_BYTES", 64 * mib),
            cell_rows=read("EVERMATTER_KEPT_WRITE_CELL_MAX_ROWS", 256),
            cell_bytes=read("EVERMATTER_KEPT_WRITE_CELL_MAX_BYTES", 256 * mib),
        )


@dataclass(frozen=True, slots=True)
class Keeping:
    """The outcome of one kept write: the row's id, or why nothing was kept."""

    intake_id: str | None
    attempts: int = 0
    not_kept: NotKept | None = None
    #: A new row that holds the attempt's input: it takes the attempt's staged files.
    created: bool = False
    #: The intake missed its bound, so the claim store holds the input under this id until a sweep writes the row
    #: (`write_intake_held`). `files_left`: the call had files, which a held input does not hold.
    held: bool = False
    files_left: bool = False
    #: The attempt that a missed write would have stored, with the target and the guard that it read.
    missed: Attempt | None = field(default=None, compare=False, repr=False)


#: Each input not kept, by its `NotKept` cause, and the time of the last one (`/metrics.json`).
MISSES_METRIC = "evermatter_kept_write_misses_total"
LAST_MISS_METRIC = "evermatter_kept_write_last_miss_unixtime"


def _count_miss(cause: str) -> None:
    from . import metrics

    metrics.inc_counter(MISSES_METRIC, {"cause": cause})
    metrics.set_gauge(LAST_MISS_METRIC, int(time.time()))
    if cause == "unavailable":
        log.warning("a refused save's input could not be kept within its bound")
    else:
        log.warning("a refused save's input was not kept: %s", cause)


def digest(arguments: Any) -> str:
    """The digest that identical refusals share: the stored arguments' canonical JSON.

    A reference in the arguments hashes in its stored spelling, so a save sent again with the same
    reference in the other scheme finds the row that its first refusal kept.
    """
    stored = context_refs.stored_values(arguments)
    text = json.dumps(stored, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- schema


def _kept_rows(row: str) -> str:
    # A row holds a place while it keeps an input: a redeem, a settlement or a later save that
    # closes it drops its arguments, and a row written past a cap never held one.
    return (f"(CASE WHEN {row}.kept_custody = 1 AND {row}.superseded_at IS NULL "
            f"AND {row}.arguments IS NOT NULL THEN 1 ELSE 0 END)")


def _kept_bytes(row: str) -> str:
    return (f"(CASE WHEN {row}.kept_custody = 1 THEN COALESCE(length(CAST({row}.arguments AS BLOB)), 0) "
            f"+ COALESCE({row}.pinned_bytes, 0) ELSE 0 END)")


def _open_kept(row: str) -> str:
    # The save notice counts an open kept row once its grace ends; a redeem in progress is not open.
    return f"(CASE WHEN {row}.state = '{KEPT}' AND {row}.superseded_at IS NULL THEN 1 ELSE 0 END)"


def _unknown(row: str | None = None) -> str:
    from .write_intake import FAILED

    column = f"{row}." if row else ""
    return f"({column}state = '{FAILED}' AND {column}error_code IS '{OUTCOME_UNKNOWN}')"


#: The sweep's read of redeems that ended with an unknown outcome (`write_intake_redeem._sweep_unknown`).
UNKNOWN_REDEEM_INDEX = "intake_unknown_redeem"


def unknown_redeem_sql() -> str:
    """A row that a redeem's claim left failed with an unknown outcome, which that claim can still settle."""
    return f"{_unknown()} AND redeem_key IS NOT NULL"


def unknown_redeems_indexed(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                        (UNKNOWN_REDEEM_INDEX,)).fetchone() is not None


def _install_unknown_redeems(conn: sqlite3.Connection) -> None:
    if not unknown_redeems_indexed(conn):
        conn.execute(f"CREATE INDEX {UNKNOWN_REDEEM_INDEX} ON intake(seq) WHERE {unknown_redeem_sql()}")


def _resendable_target_sql() -> str:
    from .write_intake import FAILED
    from .write_intake_settle import NOT_LANDED_CODE

    # Unknown failures stay open for the owner. Index the distinction for a target seek.
    return f"(state = '{KEPT}' OR (state = '{FAILED}' AND error_code = '{NOT_LANDED_CODE}'))"


def _answerable_failure_sql() -> str:
    """A failed queued save with no custody whose failure proves that nothing committed.

    A failure that may have committed (`unresolved_effect_sql`), a partly stored batch and a confirmed cleanup
    keep their own next step, whatever target they name.
    """
    from .write_intake import FAILED, INCOMPLETE_SAVE
    from .write_intake_access import CONFIRMED_CLEANUP, unresolved_effect_sql

    return (f"state = '{FAILED}' AND kept_custody = 0 AND NOT {unresolved_effect_sql()} "
            f"AND error_code IS NOT '{INCOMPLETE_SAVE}' AND error_code IS NOT '{CONFIRMED_CLEANUP}'")


def _install_later_save(conn: sqlite3.Connection) -> None:
    """The column, index and per-scope count that mark a failed queued save answered by a later save."""
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
                    (LATER_COUNTS,)).fetchone() is not None:
        return
    if "later_save_at" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN later_save_at REAL")
    conn.execute(f"CREATE INDEX IF NOT EXISTS {FAILED_TARGET_INDEX} "
                 "ON intake(target_collection, target_item, scope) WHERE state = 'failed' AND kept_custody = 0")
    conn.execute("DROP INDEX IF EXISTS intake_later_save")  # an unreleased build counted marks on this index
    conn.execute(f"CREATE TABLE {LATER_COUNTS} (scope TEXT PRIMARY KEY, n INTEGER NOT NULL)")
    member = "{row}.state = 'failed' AND {row}.later_save_at IS NOT NULL"
    add = (f"INSERT INTO {LATER_COUNTS} (scope, n) SELECT COALESCE(NEW.scope, ''), 1 WHERE {member.format(row='NEW')} "
           "ON CONFLICT(scope) DO UPDATE SET n = n + 1")
    remove = (f"UPDATE {LATER_COUNTS} SET n = n - 1 "
              f"WHERE {member.format(row='OLD')} AND scope = COALESCE(OLD.scope, '')")
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS intake_later_insert AFTER INSERT ON intake "
                 f"WHEN {member.format(row='NEW')} BEGIN {add}; END")
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS intake_later_update AFTER UPDATE OF state, later_save_at, scope ON intake "
                 f"WHEN ({member.format(row='OLD')}) OR ({member.format(row='NEW')}) BEGIN {remove}; {add}; END")
    conn.execute(f"CREATE TRIGGER IF NOT EXISTS intake_later_delete AFTER DELETE ON intake "
                 f"WHEN {member.format(row='OLD')} BEGIN {remove}; END")
    # Marks only land on rows of the failed-target index (`_answerable_failure_sql` needs kept_custody 0).
    conn.execute(f"INSERT INTO {LATER_COUNTS} (scope, n) SELECT COALESCE(scope, ''), COUNT(*) "
                 f"FROM intake INDEXED BY {FAILED_TARGET_INDEX} "
                 "WHERE state = 'failed' AND kept_custody = 0 AND later_save_at IS NOT NULL GROUP BY 1")


def _charge(row: str, sign: str) -> list[str]:
    # One statement per totals row: the row's scope and the cell. A row without the mark charges zero.
    statements = []
    for key in (f"COALESCE({row}.scope, '')", f"'{_CELL}'"):
        statements.append(f"INSERT OR IGNORE INTO intake_kept_totals (scope, kept_rows, kept_bytes, version) "
                          f"SELECT {key}, 0, 0, {FORMULA_VERSION} WHERE {row}.kept_custody = 1")
        statements.append(f"UPDATE intake_kept_totals SET kept_rows = kept_rows {sign} {_kept_rows(row)}, "
                          f"kept_bytes = kept_bytes {sign} {_kept_bytes(row)}, "
                          f"open_kept = open_kept {sign} {_open_kept(row)} "
                          f"WHERE {row}.kept_custody = 1 AND scope = {key}")
    return statements


def _install_triggers(conn: sqlite3.Connection) -> None:
    for name in ("intake_kept_insert", "intake_kept_update", "intake_kept_delete"):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    # Every row charges at once: the kept totals need no enrolment cursor.
    conn.execute("CREATE TRIGGER intake_kept_insert AFTER INSERT ON intake BEGIN "
                 + "; ".join(_charge("NEW", "+")) + "; END")
    conn.execute(f"CREATE TRIGGER intake_kept_update AFTER UPDATE OF {', '.join(CHARGE_COLUMNS)} ON intake BEGIN "
                 + "; ".join(_charge("OLD", "-") + _charge("NEW", "+")) + "; END")
    conn.execute("CREATE TRIGGER intake_kept_delete AFTER DELETE ON intake BEGIN "
                 + "; ".join(_charge("OLD", "-")) + "; END")
    _install_unknown_counts(conn)


def _install_unknown_counts(conn: sqlite3.Connection) -> None:
    """Count each receipt scope's outcome-unknown rows, kept or not, for the save notice.

    The receipt counts give a scope's failed rows; these rows are failed rows whose outcome nobody
    can tell, which the notice counts apart. The triggers fire only for such rows.
    """
    from .write_intake_access import receipt_scope_sql

    for name in ("intake_unknown_insert", "intake_unknown_update", "intake_unknown_delete"):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_unknown_counts "
                 "(scope TEXT PRIMARY KEY, n INTEGER NOT NULL)")
    add = ("INSERT INTO intake_unknown_counts (scope, n) SELECT {scope}, 1 WHERE {member} "
           "ON CONFLICT(scope) DO UPDATE SET n = n + 1")
    remove = "UPDATE intake_unknown_counts SET n = n - 1 WHERE {member} AND scope = {scope}"
    old = {"scope": receipt_scope_sql("OLD"), "member": _unknown("OLD")}
    new = {"scope": receipt_scope_sql("NEW"), "member": _unknown("NEW")}
    conn.execute(f"CREATE TRIGGER intake_unknown_insert AFTER INSERT ON intake "
                 f"WHEN {new['member']} BEGIN {add.format(**new)}; END")
    conn.execute(f"CREATE TRIGGER intake_unknown_update "
                 f"AFTER UPDATE OF state, error_code, principal ON intake "
                 f"WHEN {old['member']} OR {new['member']} "
                 f"BEGIN {remove.format(**old)}; {add.format(**new)}; END")
    conn.execute(f"CREATE TRIGGER intake_unknown_delete AFTER DELETE ON intake "
                 f"WHEN {old['member']} BEGIN {remove.format(**old)}; END")
    conn.execute(f"CREATE INDEX IF NOT EXISTS intake_outcome_unknown ON intake(seq) "
                 f"WHERE {_unknown()}")
    conn.execute("DELETE FROM intake_unknown_counts")
    conn.execute(f"INSERT INTO intake_unknown_counts (scope, n) "
                 f"SELECT {receipt_scope_sql('intake')}, COUNT(*) "
                 f"FROM intake INDEXED BY intake_outcome_unknown WHERE {_unknown()} GROUP BY 1")


def _recount(conn: sqlite3.Connection) -> None:
    """Rewrite the kept totals from one aggregate over the marked rows; the kept caps bound it."""
    conn.execute("DELETE FROM intake_kept_totals")
    conn.execute(
        "INSERT INTO intake_kept_totals (scope, kept_rows, kept_bytes, open_kept, version) "
        f"SELECT COALESCE(scope, ''), SUM({_kept_rows('intake')}), SUM({_kept_bytes('intake')}), "
        f"SUM({_open_kept('intake')}), ? "
        "FROM intake INDEXED BY intake_kept_mark WHERE kept_custody = 1 GROUP BY COALESCE(scope, '')",
        (FORMULA_VERSION,),
    )
    conn.execute(
        "INSERT INTO intake_kept_totals (scope, kept_rows, kept_bytes, open_kept, version) "
        "SELECT ?, COALESCE(SUM(kept_rows), 0), COALESCE(SUM(kept_bytes), 0), "
        "COALESCE(SUM(open_kept), 0), ? "
        "FROM intake_kept_totals",
        (_CELL, FORMULA_VERSION),
    )


def ready(conn: sqlite3.Connection) -> bool:
    """Is the kept schema at this release's formula? One point read."""
    try:
        row = conn.execute("SELECT version FROM intake_kept_totals WHERE scope = ?", (_CELL,)).fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None and row[0] == FORMULA_VERSION


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Install the kept columns, the kept totals and their triggers.

    Runs inside the caller's write transaction, in every mode: the admission enrolment returns at once
    outside early receipts mode, so the kept caps cannot depend on it. A store whose kept totals carry
    another formula version gets the current triggers and a recount in the same transaction.
    """
    from . import write_intake_capacity

    current = ready(conn)
    if current and write_intake_capacity.formula_current(conn):
        # Added after the kept formula: idempotent installs upgrade a current store, where a rebuild would recount.
        _install_later_save(conn)
        _install_unknown_redeems(conn)
        _add_late_columns(conn)
        return
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    for name, declaration in _COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE intake ADD COLUMN {name} {declaration}")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_kept_totals (scope TEXT PRIMARY KEY, "
                 "kept_rows INTEGER NOT NULL, kept_bytes INTEGER NOT NULL, version INTEGER NOT NULL)")
    # The save notice's counts (`write_intake_notice`), kept with the totals by the same triggers.
    totals = {row[1] for row in conn.execute("PRAGMA table_info(intake_kept_totals)")}
    if "open_kept" not in totals:
        conn.execute("ALTER TABLE intake_kept_totals "
                     "ADD COLUMN open_kept INTEGER NOT NULL DEFAULT 0")
    conn.execute(f"CREATE INDEX IF NOT EXISTS intake_kept_grace ON intake(scope, told_at) "
                 f"WHERE state = '{KEPT}' AND superseded_at IS NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_mark ON intake(scope) WHERE kept_custody = 1")
    if not current:
        # Earlier stores indexed superseded rows under these names.
        conn.execute("DROP INDEX IF EXISTS intake_kept_attempt")
        conn.execute("DROP INDEX IF EXISTS intake_kept_target")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_attempt ON intake(scope, command, argument_digest, state) "
                 "WHERE argument_digest IS NOT NULL AND superseded_at IS NULL AND kept_custody = 1")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_target "
                 f"ON intake(target_collection, target_item, state, scope, {_resendable_target_sql()}) "
                 "WHERE target_collection IS NOT NULL AND superseded_at IS NULL AND kept_custody = 1")
    _install_later_save(conn)
    conn.execute("CREATE INDEX IF NOT EXISTS intake_claim_key ON intake(claim_key) WHERE claim_key IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_links ON intake(links_until) "
                 "WHERE links_until IS NOT NULL")
    # The dead-claim sweep's skips (`claims_named`): a redeem's own claim, and an open receipt's
    # claim where the store has receipts that name one (`write_intake._add_replay_key` indexes a
    # column it adds later).
    conn.execute("CREATE INDEX IF NOT EXISTS intake_redeem_key ON intake(redeem_key) "
                 "WHERE redeem_key IS NOT NULL")
    _install_unknown_redeems(conn)
    _add_late_columns(conn)
    _install_unclassified(conn)
    if "replay_key" in present:
        conn.execute(REPLAY_KEY_INDEX)
    if not current:
        _install_triggers(conn)
        _recount(conn)
    write_intake_capacity.upgrade_formula(conn)


def _totals(conn: sqlite3.Connection, scope: str) -> tuple[tuple[int, int], tuple[int, int]]:
    rows = dict.fromkeys((scope, _CELL), (0, 0))
    for key, kept_rows, kept_bytes in conn.execute(
        "SELECT scope, kept_rows, kept_bytes FROM intake_kept_totals WHERE scope IN (?, ?)", (scope, _CELL),
    ):
        rows[key] = (kept_rows, kept_bytes)
    return rows[scope], rows[_CELL]


def _full(limits: Limits, scope_totals: tuple[int, int], cell_totals: tuple[int, int], size: int) -> NotKept | None:
    if scope_totals[0] + 1 > limits.scope_rows:
        return "scope_rows"
    if scope_totals[1] + size > limits.scope_bytes:
        return "scope_bytes"
    if cell_totals[0] + 1 > limits.cell_rows:
        return "cell_rows"
    if cell_totals[1] + size > limits.cell_bytes:
        return "cell_bytes"
    return None


# --------------------------------------------------------------------------- the one upsert


@dataclass(frozen=True, slots=True)
class Attempt:
    """One exit of a covered save, in the form the row stores."""

    command: str
    arguments: Mapping[str, Any]
    form: ArgumentForm
    principal: Mapping[str, Any]
    surface: Mapping[str, Any] | None
    scope: str
    error_code: str
    error: Mapping[str, Any]
    #: The resend lookup key. None derives it from the arguments when the row is written.
    target: tuple[str | None, str | None] | None = None
    #: The guard values an `update` row is held to, read with its target.
    guard: Mapping[str, Any] | None = None
    #: The guard's canonical target where its binder uses a different key from the resend lookup.
    resolved_target: tuple[str, str] | None = None
    claim_key: str | None = None
    #: The claim that the same call takes when it is sent again (`settle_landed`). None for a call that takes none.
    resend_claim: str | None = None
    #: A reply names the row: it waits out the grace before the notice counts it.
    told: bool = True
    state: str = KEPT
    title: str | None = None
    #: The call that wrote it. A second write by the same call (the claim site and the completion hook can both reach
    #: one abandoned request) changes nothing.
    write_attempt: str | None = None
    #: What an `applied` or `failed` row records of how it ended (`outcome`): inferred applied, or outcome unknown.
    outcome: Mapping[str, Any] | None = None
    #: The override its redeem leaves to fill with the row's current id, or `NO_REDEEM` (`Capture.filled`).
    fill: str | None = None
    #: False for a row that records how a save ended and keeps no input: commit evidence proved it
    #: landed.
    keeps_input: bool = True
    #: A crash or outcome-unknown row: it records how its save ended even past a cap, without its
    #: input.
    ending: bool = False
    #: The call that identifies the attempt, where the stored one names pinned files
    #: (`write_intake_pins.Pinning.identity`).
    identity: Mapping[str, Any] | None = None
    #: The row's `file_states`, and the bytes of its pinned files, which the byte caps count.
    files: Sequence[Mapping[str, Any]] = ()
    pinned_bytes: int = 0
    #: Whether an outcome-unknown row is read-first (`read_first_of`); None for every other row.
    read_first: bool | None = None
    #: A write that misses its bound is held instead (`write_intake_held.keep`), which counts the miss of both stores.
    held_on_miss: bool = False


def read_first_of(command: Any, leaf: Mapping[str, Any] | None) -> bool:
    """Whether a save whose outcome is unknown is read-first: an update whose call states no exact version of its
    target (OpenSpec settle-unknown-save-outcomes, decision 3). A later save of its target marks it too (`settle_resend`).

    A save whose custody or call cannot be read counts as read-first: no step then asks for a resend where the target
    may have changed.
    """
    from . import write_intake
    from .commands import save_custody

    named = command if not isinstance(command, str) else write_intake.command_named(command)
    try:
        custody = None if named is None or leaf is None else save_custody(named, leaf)
    except Exception:  # noqa: BLE001 - an unreadable call is classified the safe way
        log.debug("an unknown save's custody could not be read", exc_info=True)
        custody = None
    if custody is None:
        return True
    # `effect` is `operation_entries.EffectKind`, a closed registry value; only an edit can overwrite a newer value.
    return custody.effect == "update" and not custody.states_version(leaf)


def keep(vault_root: Path, attempt: Attempt, *, bound: float | None = None,
         limits: Limits | None = None, pinning: Pinning | None = None) -> Keeping:
    """Write one exit's row: a new `kept` row, or one more attempt on an identical open row.

    `bound` defaults to `WRITE_BOUND_SECONDS`, read when `keep` runs. A refusal that a caller waits for may take
    `REFUSED_BOUND_SECONDS` instead: a late answer costs less than the input. The target key's read keeps the short one.
    Never raises for a store fault: a miss within `bound` is `unavailable` and is counted. A store that is still to
    be created, or whose creation was cut short, is created outside the bound, which then starts again.
    """
    from . import write_intake

    if not write_intake.store_path(vault_root).exists():
        _create_store(vault_root)
    # The bound covers the target key's read, which takes at most its share, and the upsert up to its last
    # check; the commit's own flush comes after that check.
    started = time.monotonic()
    wait = bound
    if bound is None:
        bound = WRITE_BOUND_SECONDS
        wait = max(bound, REFUSED_BOUND_SECONDS) if _refusal_awaited(attempt) else bound
    deadline = started + wait
    if attempt.target is None:
        # Read before any cap can drop the input, so a row written without it still has its key.
        key_deadline = started + bound * _KEY_SHARE
        target, guard, resolved_target = _written_key(vault_root, attempt, key_deadline)
        attempt = replace(attempt, target=target or (), guard=guard, resolved_target=resolved_target)
    encoded = write_intake._json(attempt.arguments) if attempt.keeps_input else None  # noqa: SLF001
    size = len(encoded.encode("utf-8")) if encoded is not None else 0
    oversized = size > write_intake.MAX_ARGUMENT_BYTES
    if oversized:
        _count_miss("too_large")
        if not attempt.ending:
            return Keeping(None, not_kept="too_large")
        # An ending row records how its save ended even when its input cannot be kept.
        encoded, size = None, 0
    limits = limits or Limits.configured()
    try:
        try:
            keeping = _keep(vault_root, attempt, encoded, size, deadline, limits, pinning=pinning)
        except sqlite3.OperationalError as error:
            if not _no_table(error):
                raise
            _create_store(vault_root)
            keeping = _keep(vault_root, attempt, encoded, size, time.monotonic() + wait, limits, pinning=pinning)
        if oversized and keeping.intake_id is not None:
            return replace(keeping, not_kept="too_large")
        return keeping
    except Exception as error:  # noqa: BLE001 - keeping fails open: the refusal still answers
        log.warning("a refused save's input could not be kept: %s", type(error).__name__)
        if not attempt.held_on_miss:
            _count_miss("unavailable")
        return Keeping(None, not_kept="unavailable", missed=attempt)


def _refusal_awaited(attempt: Attempt) -> bool:
    """Whether a caller waits for this refusal on its own thread, and the refusal is no busy answer.

    An abandoned request (`told` is False) can be kept on the store's request thread, which must not wait here.
    """
    from . import save_answer

    return attempt.told and not save_answer.is_busy_code(attempt.error_code)


def keep_with_files(vault_root: Path, attempt: Attempt, *,
                    saved: Sequence[Mapping[str, Any]] = (),
                    sent: Mapping[str, Any] | None = None) -> Keeping:
    """`keep`, where the save's unstored staged files go with a new row as pinned files.

    The stored call names each by its pinned handle, and the row is found again by the files' bytes
    (`write_intake_pins.identity`). The save's exit releases every staged file as the command
    would have released it (`write_intake_pins.deferral`). `saved` names the files that a partly
    saved capture stored, which the row records and its redeem does not send again; `sent` is
    that capture's whole call, which identifies the row.
    """
    from . import write_intake, write_intake_pins

    declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
    identity = write_intake_pins.identity(sent if sent is not None else attempt.arguments, declared)
    # An applied row keeps no files: nothing would ever release them.
    keeps = attempt.keeps_input and attempt.state != write_intake.APPLIED
    files = write_intake_pins.waiting() if keeps else []
    pinning = write_intake_pins.plan(attempt.arguments, files, declared) if files else None
    states = [{**receipt, "state": "stored"} for receipt in saved]
    if pinning is None:
        return keep(vault_root, replace(attempt, identity=identity, files=states))
    with write_intake_pins.holding(pinning) as held:
        if not held:
            if not attempt.held_on_miss:
                _count_miss("unavailable")
            return Keeping(None, not_kept="unavailable")
        keeping = keep(vault_root, replace(
            attempt, arguments=pinning.arguments, identity=identity, files=[*states, *pinning.states()],
            pinned_bytes=pinning.size,
        ), pinning=pinning)
        if keeping.created and keeping.intake_id is not None:
            write_intake_pins.published(vault_root, keeping.intake_id, pinning)
        return keeping


class _NotPrepared(Exception):
    """The store does not exist yet, or lacks this release's kept schema."""


def upgrade_at_start(vault_root: Path) -> None:
    """Bring an existing store to the kept schema when the serving process starts, off any reply.

    Otherwise the first kept write after an upgrade adds the schema, and its busy reply runs past
    the answer budget. A vault with no store keeps none: creating one changes the vault's private
    identities, which only a save may do. A later keep can prepare the store within its own bound.
    """
    from . import serving_vault, write_intake

    if serving_vault.read_only(vault_root) or not write_intake.store_path(vault_root).exists():
        return
    try:
        deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
        store = write_intake._write  # noqa: SLF001
        with store(vault_root, deadline=deadline, work_deadline=deadline) as conn:
            ensure_schema(conn)
    except Exception:  # noqa: BLE001 - a later keep can prepare the store within its bound
        log.warning("the intake store could not take the kept schema at start", exc_info=True)


def _create_store(vault_root: Path) -> None:
    """Create the vault's intake store before a keep's bound starts, waiting for a lock no longer than that bound.

    Creating it commits twice with a full flush, which on a slow disk takes the whole kept-write bound:
    charged to the bound, a vault's first refused save lost its input. So the creation's work gets the store's
    own timeout, but a wait for another process's lock gets only what is left of the kept-write bound: a peer
    that holds the new store must not stretch the busy answer. Only a save creates the store, so this runs in the first keep,
    not at start (`upgrade_at_start`). A failure here leaves the bounded path to try again and to count the miss.
    """
    from . import write_intake

    try:
        started = time.monotonic()
        store = write_intake._write  # noqa: SLF001
        with store(vault_root, create=True, deadline=started + WRITE_BOUND_SECONDS,
                   work_deadline=started + write_intake._STORE_TIMEOUT_SECONDS) as conn:  # noqa: SLF001
            _index_empty_store(conn)
    except Exception:  # noqa: BLE001 - the bounded keep below tries again and counts its miss
        log.warning("the intake store could not be created before a keep", exc_info=True)


def _no_table(error: BaseException) -> bool:
    """Whether a write failed because the store's file has no intake table: its creation was cut short.

    The failed write itself tells it. A look at the store afterwards can find the table that another keep made since.
    """
    return isinstance(error, sqlite3.OperationalError) and str(error) == "no such table: intake"


def _index_empty_store(conn: sqlite3.Connection) -> None:
    """Give an empty store its scope index, before the first kept row makes it non-empty.

    On an empty store the index is one small write; a store that holds rows gets it in batches, outside a keep.
    """
    from . import write_intake_access

    if not write_intake_access.indexed(conn) and conn.execute("SELECT 1 FROM intake LIMIT 1").fetchone() is None:
        write_intake_access.ensure_index(conn)


@contextmanager
def _transaction(vault_root: Path, deadline: float, *, prepare: bool = False) -> Iterator[sqlite3.Connection]:
    """Use one deadline for opening, preparing and writing the kept store."""
    from . import write_intake, write_intake_capacity

    if time.monotonic() >= deadline:
        raise TimeoutError
    with ExitStack() as active:
        created = False
        store = write_intake._write  # noqa: SLF001
        try:
            conn = active.enter_context(store(vault_root, deadline=deadline, work_deadline=deadline))
        except FileNotFoundError:
            if not prepare:
                raise _NotPrepared from None
            if time.monotonic() >= deadline:
                raise TimeoutError from None
            conn = active.enter_context(store(vault_root, create=True, deadline=deadline, work_deadline=deadline))
            created = True
        if created or not (ready(conn) and write_intake_capacity.formula_current(conn)):
            if not prepare:
                raise _NotPrepared
            ensure_schema(conn)
        # No part of the branch above: a first keep that ran out of time leaves a store with the kept schema and no index.
        if prepare:
            _index_empty_store(conn)
        # Every kept write may name the columns, and a store from an older release lacks them.
        _add_late_columns(conn)
        yield conn
        if time.monotonic() >= deadline:
            raise TimeoutError


def _keep(vault_root: Path, attempt: Attempt, encoded: str | None, size: int, deadline: float,
          limits: Limits, *, pinning: Pinning | None) -> Keeping:
    from . import write_intake, write_intake_pins

    with _transaction(vault_root, deadline, prepare=True) as conn:
        now = time.time()
        if attempt.claim_key is not None:
            # One attempt has one row: a sweep cut short after its write resumes here and writes no second one. A
            # claim can take new attempts (`claim_hold`), so only the row of this attempt counts.
            swept = conn.execute("SELECT id, attempt_count FROM intake INDEXED BY intake_claim_key "
                                 "WHERE claim_key = ? AND write_attempt IS ? LIMIT 1",
                                 (attempt.claim_key, attempt.write_attempt)).fetchone()
            if swept is not None:
                return Keeping(swept["id"], attempts=swept["attempt_count"])
        identity = attempt.identity if attempt.identity is not None else attempt.arguments
        argument_digest = digest(identity) if encoded is not None else None
        # The own-call digest stays even where a cap drops the input, so a resend that lands still
        # marks the row as closed by its own call (`_settle_resend`).
        resend_digest = digest(identity)
        told_at = now if attempt.told else None
        error = write_intake._report_json(dict(attempt.error))  # noqa: SLF001
        existing = None if argument_digest is None else conn.execute(
            "SELECT id, attempt_count, write_attempt FROM intake INDEXED BY intake_kept_attempt "
            "WHERE scope = ? AND command = ? AND argument_digest = ? AND state = ? AND superseded_at IS NULL "
            "AND kept_custody = 1 LIMIT 1",
            (attempt.scope, attempt.command, argument_digest, attempt.state),
        ).fetchone()
        if existing is not None:
            if attempt.write_attempt is not None and existing["write_attempt"] == attempt.write_attempt:
                return Keeping(existing["id"], attempts=existing["attempt_count"])
            # A new attempt replaces the grace timestamp, including when no reply named it. An unknown attempt
            # records its own classification and claim, from its own outcome time.
            conn.execute(
                "UPDATE intake SET attempt_count = attempt_count + 1, error_code = ?, error = ?, updated_at = ?, "
                # The last refusal decides what the row offers, as it does in this attempt's own reply.
                "redeem_fill = ?, told_at = ?, write_attempt = ?, claim_key = COALESCE(?, claim_key), "
                "resend_claim = COALESCE(?, resend_claim), "
                "read_first = COALESCE(?, read_first), read_first_at = CASE WHEN ? THEN ? ELSE read_first_at END "
                "WHERE id = ?",
                (attempt.error_code, error, now, attempt.fill, told_at, attempt.write_attempt, attempt.claim_key,
                 attempt.resend_claim, _flag(attempt.read_first), attempt.read_first is True, now, existing["id"]),
            )
            return Keeping(existing["id"], attempts=existing["attempt_count"] + 1)
        scope_totals, cell_totals = _totals(conn, attempt.scope)
        full = _full(limits, scope_totals, cell_totals, size + attempt.pinned_bytes)
        if full is not None:
            _count_miss(full)
            if not attempt.ending:
                return Keeping(None, not_kept=full)
            # A crash or outcome-unknown row still records how its save ended: past a cap it is
            # written without its input, and the reply says so.
            encoded, argument_digest = None, None
        intake_id = uuid.uuid4().hex
        # Only a row that keeps the input takes the attempt's files.
        if encoded is not None and attempt.files and pinning is not None:
            write_intake_pins.place(vault_root, intake_id, attempt.scope, pinning, deadline=deadline)
        insert_row(conn, attempt, intake_id, encoded, argument_digest=argument_digest, resend_digest=resend_digest, now=now)
        return Keeping(intake_id, attempts=1, not_kept=full, created=encoded is not None)


def insert_row(conn: sqlite3.Connection, attempt: Attempt, intake_id: str, encoded: str | None, *,
               argument_digest: str | None, resend_digest: str, now: float) -> None:
    """Insert the attempt's row, dated `now`, in the caller's write transaction. `encoded` is the input that it keeps."""
    from . import write_intake, write_intake_pins

    pins = encoded is not None and bool(attempt.files)
    declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
    names_link = encoded is not None and write_intake_pins.names_link(attempt.arguments, declared)
    collection, item = (tuple(attempt.target or ()) + (None, None))[:2]
    write_intake._add_declaration_marker(conn)  # noqa: SLF001 - one seek; an upgraded store lacks the column
    seq = conn.execute(
        "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
        "next_attempt_at, error_code, error, finished_at, argument_form, argument_digest, attempt_count, "
        "scope, target_collection, target_item, claim_key, told_at, kept_custody, write_attempt, outcome, "
        # A kept row never replays, so it cannot change a declaration before a later save does.
        "redeem_fill, declaration_change, file_states, pinned_bytes, links_until, "
        "resolved_guard, resolved_target, resend_digest, read_first, read_first_at, resend_claim) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 1, ?, ?, ?, 0, "
        "?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            intake_id, attempt.command, encoded, write_intake._json(dict(attempt.principal)),  # noqa: SLF001
            write_intake._json(dict(attempt.surface)) if attempt.surface else None,  # noqa: SLF001
            attempt.state, now, now, now, attempt.error_code,
            write_intake._report_json(dict(attempt.error)),  # noqa: SLF001
            now if attempt.state in (write_intake.FAILED, write_intake.APPLIED) else None,
            attempt.form, argument_digest, attempt.scope,
            _key_text(collection), _key_text(item), attempt.claim_key, now if attempt.told else None,
            attempt.write_attempt,
            write_intake._json(dict(attempt.outcome)) if attempt.outcome else None,  # noqa: SLF001
            attempt.fill,
            write_intake._json(list(attempt.files)) if pins else None,  # noqa: SLF001
            attempt.pinned_bytes if pins else 0,
            now + GRACE_SECONDS if names_link else None,
            write_intake._json(dict(attempt.guard)) if attempt.guard else None,  # noqa: SLF001
            write_intake._json(attempt.resolved_target) if attempt.resolved_target else None,  # noqa: SLF001
            resend_digest, _flag(attempt.read_first), now if attempt.read_first else None,
            attempt.resend_claim,
        ),
    ).lastrowid
    if attempt.title:
        write_intake._add_titles(conn)  # noqa: SLF001
        conn.execute("INSERT INTO intake_titles (seq, title) VALUES (?, ?)", (seq, attempt.title))


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _now() -> float:
    return time.time()


def drop_links(vault_root: Path, *, limit: int) -> int:
    """Drop each link that a kept or failed row names and never staged, once its grace ends.

    A staged file is pinned instead, so the row keeps it. Each file whose link goes is recorded in
    `file_states`, and a redeem asks for it again (`write_intake_pins.unattached`). One bounded
    write transaction over the rows that name such a link; returns the number of rows read.
    """
    from . import write_intake, write_intake_pins

    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        with _transaction(vault_root, deadline) as conn:
            rows = conn.execute(
                "SELECT id, state, command, argument_form, surface, arguments, file_states "
                "FROM intake INDEXED BY intake_kept_links "
                "WHERE links_until IS NOT NULL AND links_until <= ? AND state != ? "
                "ORDER BY links_until LIMIT ?",
                (_now(), REDEEMING, limit),
            ).fetchall()
            updates = []
            for row in rows:
                arguments = row["arguments"]
                file_states = row["file_states"]
                if arguments is None or row["state"] not in (KEPT, write_intake.FAILED):
                    updates.append((arguments, file_states, False, row["id"]))
                    continue
                surface = json.loads(row["surface"]) if row["surface"] else {}
                declared = write_intake_pins.parameters(
                    row["command"], row["argument_form"] or "leaf", surface.get("tool"),
                )
                kept, dropped = write_intake_pins.without_links(json.loads(arguments), declared)
                if dropped:
                    encode = write_intake._json  # noqa: SLF001
                    arguments = encode(kept)
                    file_states = encode([*write_intake_pins.states(file_states), *dropped])
                updates.append((arguments, file_states, bool(dropped), row["id"]))
            conn.executemany(
                "UPDATE intake SET arguments = ?, file_states = ?, links_until = NULL, "
                "prepared_decision = CASE WHEN ? THEN NULL ELSE prepared_decision END WHERE id = ?",
                updates,
            )
            return len(updates)
    except (_NotPrepared, FileNotFoundError):
        return 0


def _key_text(value: Any) -> str | None:
    if value is None:
        return None
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


# --------------------------------------------------------------------------- the seam's exits

#: The door and operation that redeem a kept save (`review.redeem_save` of the review write command).
REDEEM_TOOL = "manage_memory"
REDEEM_OPERATION = "review.redeem_save"
#: What the reply says in place of a reference when the input was not kept, by cause (a closed set, `NotKept`).
_NOT_KEPT_BECAUSE = {  # nosemgrep: ep-word-dict -- keyed by the closed `NotKept` causes this module defines.
    "scope_rows": "this connection already holds as many kept saves as it may",
    "scope_bytes": "this connection's kept saves already fill the space they may use",
    "cell_rows": "this vault already holds as many kept saves as it may",
    "cell_bytes": "this vault's kept saves already fill the space they may use",
    "too_large": "it is too large to keep: a kept save holds at most {limit} MiB",
}


def _because(not_kept: str) -> str:
    """Why an input was not kept, with the argument limit read from the intake."""
    from . import write_intake

    mebibytes = write_intake.MAX_ARGUMENT_BYTES // (1024 * 1024)
    return _NOT_KEPT_BECAUSE[not_kept].format(limit=mebibytes)


_RESEND = "Send the save again with the correction."
_NOT_CONFIRMED_LEAD = "Not confirmed:"
_FULL_ON_PERSONAL = ("Kept saves are full: the owner can review them, or run `evermatter intake list` on the "
                     "vault's host.")
_UNAVAILABLE = "Evermatter could not keep your input this time."
#: What "kept" means, said plainly. The reference is in the structured `kept` part, never in this text: an agent that
#: reads an internal reference in a message repeats it to the person (a real-model replay of an unconfirmed save did).
_HELD_COPY = "Evermatter holds a copy so the save can be recovered, and does not retry it on its own."


def _kept_is(subject: str) -> str:
    """The sentence that says a copy of `subject` is held; it names no reference."""
    return f"{subject} kept: {_HELD_COPY}"


#: The fate of a save whose input is kept, as its reply says it: the same sentence on every surface.
INPUT_KEPT = _kept_is("Your input is")
#: An unknown save's copy cannot be redeemed until the row is settled, so its sentence promises no recovery.
INPUT_HELD_UNKNOWN = "Your input is kept: Evermatter holds a copy while the outcome is unknown, and does not retry it on its own."


#: A held input (`write_intake_held`): the intake missed its bound, and a sweep places the input soon.
HELD = "held"
_INPUT_RECEIVED_BUSY = "Your input was received and is not placed yet."
INPUT_RECEIVED = f"{_INPUT_RECEIVED_BUSY} {_HELD_COPY}"
INPUT_RECEIVED_UNKNOWN = (f"{_INPUT_RECEIVED_BUSY} Evermatter holds a copy while the outcome is unknown, and does not "
                          "retry it on its own.")
_FILES_NOT_HELD = "Its files are not held, so a new send must include them again."


def _received(sentence: str, keeping: Keeping) -> str:
    return f"{sentence} {_FILES_NOT_HELD}" if keeping.files_left else sentence


_WIRE_CALL: ContextVar[tuple[str, str, dict[str, Any]] | None] = ContextVar("exomem_kept_wire_call", default=None)


@contextmanager
def wire_call(tool: str, command: str, arguments: Mapping[str, Any]) -> Iterator[None]:
    """Mark this request's call as spelled by a typed tool: its kept row stores the tool's own arguments."""
    reset = _WIRE_CALL.set((tool, command, dict(arguments)))
    try:
        yield
    finally:
        _WIRE_CALL.reset(reset)


#: Stands where the agent writes the row's current id: an edit kept by a key alone stated no version to redeem on.
ROW_ID_SLOT = "<the row's current id>"
#: Stands in a row's `redeem_fill` where no redeem can land: its call stated a version that its row no longer has, and
#: another save may have changed the values, so the redeem's guard refuses every one. No argument has an empty name.
NO_REDEEM = ""
#: What the agent does with such a save instead, said wherever another kept save's redeem stands.
NEW_EDIT_STEP = ("The row has changed since the version that this save names, so no redeem can finish it. Read the row, "
                 "then send a new edit with its current id and the values you still want.")


def redeem_call(ref: str, fill: str | None = None, overrides: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The redeem that sends a kept save again; a refused redeem's own `overrides` stay in it, as its row keeps none."""
    arguments: dict[str, Any] = {"ref": ref}
    sent = dict(overrides or {})
    if fill is not None:
        sent.setdefault(fill, ROW_ID_SLOT)
    if sent:
        arguments["overrides"] = sent
    return {"tool": REDEEM_TOOL, "arguments": {"operation": REDEEM_OPERATION, "arguments": arguments}}


#: The key, in a refused redeem's stored refusal and in each later reply that offers the row's redeem, that says the
#: refused redeem sent overrides. The row keeps only this mark: a stored copy of the overrides would outlive the
#: save's dropped input and the grace end of any link they name.
OVERRIDES_NOT_KEPT = "overrides_not_kept"


def _retry(ref: str, fill: str | None, overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    from .governance import scrubber

    if fill == NO_REDEEM:
        return {"ref": ref, "next_step": NEW_EDIT_STEP}
    retry = redeem_call(ref, fill, overrides)
    cleaned, hit = scrubber.scrub_value(retry)
    if hit:
        # A redaction placeholder can become stored data if an agent resends it.
        return {"ref": ref, OVERRIDES_NOT_KEPT: True,
                "next_step": "Send the overrides again without credentials. The last retry included protected text."}
    return {"ref": ref, "redeem": cleaned}


def offer(ref: str, fill: str | None, *, unkept_overrides: Any = None) -> dict[str, Any]:
    """What each later reply offers for a kept row, from its `redeem_fill`: what the reply that kept it offered."""
    if fill == NO_REDEEM:
        return {"next_step": NEW_EDIT_STEP}
    return {"redeem": redeem_call(ref, fill), **({"fill": fill_sentence(fill)} if fill else {}),
            **overrides_not_kept(unkept_overrides)}


def overrides_not_kept_sql(table: str) -> str:
    """SQL for the mark of the row's stored refusal (`OVERRIDES_NOT_KEPT`): 1, or NULL."""
    return f"CASE WHEN json_valid({table}.error) THEN json_extract({table}.error, '$.{OVERRIDES_NOT_KEPT}') END"


def overrides_not_kept(marked: Any) -> dict[str, Any]:
    """What a reply that offers a kept row's redeem adds when its last refused redeem sent overrides."""
    if not marked:
        return {}
    return {OVERRIDES_NOT_KEPT: True,
            "next_step": "Its last redeem was refused, and the overrides that redeem sent are not kept. "
                         "Send them again in this redeem's `overrides`."}


def fill_sentence(fill: str) -> str:
    """Where the agent finds the row's current id for the override that a redeem leaves to fill."""
    return (f"Before you redeem it, set `{fill}` to the row's current id: the add or edit "
            "reply gives it, and so does a query of the collection.")


def _stored_call(command: Any, leaf: Mapping[str, Any]) -> tuple[ArgumentForm, dict[str, Any], str | None]:
    """The call a row stores: the typed tool's arguments when one spelled it, else the grouped command's."""
    from pydantic_core import to_jsonable_python

    from .governance.authorization_transport import MCP_CREDENTIAL_PARAMETER

    wire = _WIRE_CALL.get()
    if wire is not None and wire[1] == command.name:
        return "wire", {k: v for k, v in wire[2].items() if k != MCP_CREDENTIAL_PARAMETER}, wire[0]
    stored = {k: v for k, v in leaf.items() if k != MCP_CREDENTIAL_PARAMETER}
    if command.name == "edit_memory":
        # One stored form serves the flat shim and the operation form, so the guard path `operation.*` holds.
        from .edit_operations import normalize_edit_surface_arguments

        stored = normalize_edit_surface_arguments(stored)
    return "leaf", to_jsonable_python(stored), None


def _committed(refusal: Mapping[str, Any]) -> bool | None:
    """The refusal's commit state. A coded refusal without one comes before the commit."""
    outcome = refusal.get("outcome")
    if isinstance(outcome, Mapping) and "committed" in outcome:
        return outcome["committed"]
    return refusal.get("committed", False)


#: The refusal of a batch whose files could not all be taken back (`vault.BatchWriteError`).
_ROLLBACK_INCOMPLETE = "BATCH_ROLLBACK_INCOMPLETE"


def commit_answer(error: BaseException) -> bool | None:
    """What a refusal proves about its save, read the same way by a redeem, the drainer and a receipt's settlement.

    `True`: the save committed and only its reply was lost (`writer_lease._PostCommitOutcomeUncertain` carries
    `committed: true` at the top; a committed cleanup failure carries it in its outcome, and is not this). `False`:
    a coded refusal that proves nothing was written, raised as an `OpError` or as a "CODE: reason" error. `None`:
    a fault, an unknown outcome, a committed failure, or a commit that may have left parts unapplied (it carries
    `unapplied`, even as null when no result said which). So does a batch that could not take all of its files back:
    it states `committed: false`, and some of them may remain.
    """
    from . import cli_ops

    refusal = cli_ops.public_refusal(error) if isinstance(error, Exception) else None
    if refusal is None or refusal.get("code") in (OUTCOME_UNKNOWN, _ROLLBACK_INCOMPLETE):
        return None
    if refusal.get("committed") is True:
        return None if "unapplied" in refusal else True
    return False if _committed(refusal) is False else None


def _personal() -> bool:
    from . import cloud_cell

    return not cloud_cell.cloud_mode_enabled()


def person_parts_on() -> bool:
    """Whether the parts that the person's own review backs run here: the owner's notice, the
    snapshot checks before a save runs, and preparing, settling and dismissing. Always on a personal
    install. A Cloud cell holds them until its gateway can confirm the person's decision; kept rows,
    redeem and supersede run there anyway."""
    return _personal()


def keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: BaseException, *,
              resend: Callable[[], str | None] | None = None) -> BaseException:
    """Keep one refused covered save's input, mark its refusal with what was kept, return it.

    The refusal returned is `error`, with two exceptions. A partly saved capture that the dispatch reported
    as an uncertain outcome (`_partial`) answers with the capture's own refusal, which names each file it stored.
    An error that ends a save where some of it may be stored answers as an unknown outcome (`_ended`).

    The seam's one writer for a synchronous exit. It keeps nothing inside an intake replay (the replay's own row is
    the entry), for a caller whose authority the intake may not replay (a delegated session has no stored
    principal, so no scope), for a refusal that wrote a held candidate, and for a save
    whose outcome is committed or not yet known, nor on a Cloud cell that serves read-only. A save whose outcome
    nobody can tell (`MUTATION_OUTCOME_UNKNOWN`) keeps its input too, as a row that no redeem runs
    (`_settle_unknown`). Authority refusals come before this seam (the credential and owner checks in the
    transport, the Cloud read-only guard outside it), so a refusal that reaches it is the owner's own. Never raises.

    `resend` names the claim that the same call takes when it is sent again, asked only for a row that is kept.
    """
    try:
        return _keep_exit(vault_root, command, leaf, error, resend) or error
    except Exception:  # noqa: BLE001 - keeping never changes the refusal it rides on
        log.warning("a refused save's exit could not be recorded", exc_info=True)
        return error


@dataclass(frozen=True, slots=True)
class Capture:
    """A covered save's input as the seam received it, before any outcome.

    Built once per call, where the principal and the arguments are in hand. A claim stores it for a dead owner's
    sweep, an abandoned request writes its row from it, and the seam's exits use it when the call is refused.
    """

    command: str
    arguments: dict[str, Any]
    form: ArgumentForm
    tool: str | None
    principal: dict[str, Any]
    surface: dict[str, Any] | None
    scope: str
    title: str | None
    #: The call's own id: every write of one call carries it, so a second write changes nothing.
    attempt: str
    #: The argument a redeem leaves for the agent to fill with the row's current id, when an edit named its row by a
    #: key alone. The row keeps it, so every later reply that names the row names the slot too.
    fill: str | None = None
    #: That argument for every edit of a collection row, whatever its call states (`filled`). A stored claim does not
    #: repeat it: a claim's sweep reads no refusal of a row id.
    row_field: str | None = None
    #: The claim of the same call sent again (`Attempt.resend_claim`). A stored claim does not repeat it: `encode`.
    resend_claim: str | None = None

    def encode(self) -> str | None:
        """The claim's text, or None when the arguments are over the intake's bound (that input is not kept)."""
        from . import write_intake

        text = write_intake._json({  # noqa: SLF001
            "command": self.command, "arguments": self.arguments, "form": self.form, "tool": self.tool,
            "principal": self.principal, "surface": self.surface, "scope": self.scope,
            "title": self.title, "attempt": self.attempt,
            "fill": self.fill,
        })
        argument_size = len(write_intake._json(self.arguments).encode("utf-8"))  # noqa: SLF001
        return text if argument_size <= write_intake.MAX_ARGUMENT_BYTES else None

    @classmethod
    def decode(cls, text: str) -> Capture:
        data = json.loads(text)
        return cls(
            command=data["command"], arguments=data["arguments"], form=data["form"], tool=data.get("tool"),
            principal=data["principal"], surface=data.get("surface"), scope=data["scope"],
            title=data.get("title"), attempt=data["attempt"],
            fill=data.get("fill"),
        )

    def leaf(self) -> dict[str, Any] | None:
        """The grouped command's fields of the stored call, to read its target.

        None where the stored call's route is unclear.
        """
        return _leaf_of(self.command, self.arguments, self.form, self.tool)

    def filled(self, code: object) -> str | None:
        """What the row's redeem leaves to fill after a refusal with `code`.

        An id that names no row says nothing against the values, so the redeem asks for the right one. A call that
        stated a version its row no longer has gets no redeem (`NO_REDEEM`).
        """
        from . import collection_refs

        if self.row_field is not None and code == collection_refs.ROW_NOT_FOUND:
            return self.row_field
        if self.row_field is not None and code == collection_refs.ROW_STALE and self.fill is None:
            return NO_REDEEM
        return self.fill

    def attempted(self, refusal: Mapping[str, Any], *, told: bool = True, claim_key: str | None = None,
                  state: str = KEPT, outcome: Mapping[str, Any] | None = None) -> Attempt:
        return Attempt(
            command=self.command, arguments=self.arguments, form=self.form, principal=self.principal,
            surface={**(self.surface or {}), **({"tool": self.tool} if self.tool else {})} or None,
            scope=self.scope, error_code=str(refusal.get("code") or "OP_ERROR"),
            error={key: refusal[key] for key in ("code", "message", "remediation") if refusal.get(key) is not None},
            claim_key=claim_key, resend_claim=self.resend_claim, told=told, title=self.title,
            write_attempt=self.attempt, state=state, outcome=outcome,
            fill=self.filled(refusal.get("code")),
        )


def _leaf_of(
    command: str, arguments: Mapping[str, Any], form: ArgumentForm, tool: str | None
) -> dict[str, Any] | None:
    """The grouped command's fields of a stored call; None where its route is unclear."""
    if form == "leaf":
        return dict(arguments)
    from .public_tools import TOOLS

    surface = TOOLS.get(tool or "")
    if surface is None:
        return None
    route = surface.selected_route(arguments)
    if route is None:
        # The implied wire values fit more than one route, so the tool's own translation decides.
        reached, translated = _translated(surface, arguments)
        return translated if reached == command else None
    if route.command != command:
        return None
    bag = arguments.get(route.bag) if route.bag else None
    if isinstance(bag, Mapping):
        # A refusal can arrive before translation. Its bag cannot replace the wire's own fields
        # or supply the guard fields that the route derives.
        spelled = surface.leaf_spelling(
            route, {name: value for name, value in arguments.items() if name != route.bag},
        )
        supplied = {name: value for name, value in bag.items() if name not in route.derived}
        return {**supplied, **spelled}
    return surface.leaf_spelling(route, arguments)


def _translated(surface: Any, arguments: Mapping[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    """The grouped command and fields that a tool's own translation gives a stored call, or Nones where it refuses it.

    The translation is pure and reads no page. A refused call reaches it unvalidated, so it may fail anywhere.
    """
    from . import public_surface

    try:
        return surface.translate(dict(arguments), public_surface._CONTEXT)  # noqa: SLF001 - the surface's own translation context
    except Exception:  # noqa: BLE001 - a call that the tool cannot read has no clear route
        return None, None


def _written_key(vault_root: Path, attempt: Attempt,
                 deadline: float) -> tuple[
                     tuple[str, str | None] | None, dict[str, Any] | None, tuple[str, str] | None
                 ]:
    """The resend key, recorded guard and separate canonical target, read as the row's login.

    Read here, not when the call starts, so a save that commits pays no collection read for them.
    The reads stop at `deadline`, as a bounded store read stops (`request_budget.ReadCheckpoint`).
    A guard read can fail after the key is known. The redeem still has the key for its own read.
    """
    from . import (
        commands,
        request_budget,
        write_intake,
        write_intake_bound_target,
        write_intake_guard,
        write_intake_relation,
        write_intake_target,
    )
    from .command_surface import resolve_command
    from .governance.principal import request_scope

    budget = request_budget.RequestBudget(seconds=max(0.0, deadline - time.monotonic()))
    check = request_budget.ReadCheckpoint(budget, bound_store_reads=True)
    target = None
    try:
        tool = (attempt.surface or {}).get("tool")
        leaf = _leaf_of(attempt.command, attempt.arguments, attempt.form, tool)
        command = resolve_command(attempt.command, commands.product_commands_for("mcp"))
        custody = None if leaf is None or command is None else commands.save_custody(command, leaf)
        if custody is None:
            return None, None, None
        with request_scope(write_intake.restore_principal(attempt.principal)), \
                request_budget.checking(check):
            if custody.binding == "relation_review":
                proof = write_intake_relation.recorded(vault_root, leaf, dead_claim=attempt.claim_key is not None)
                return write_intake_target.key(vault_root, custody, leaf, proof), proof, None
            target = (write_intake_target.key(vault_root, custody, leaf, for_resend=True)
                      or write_intake_target.first_row_key(custody, leaf))
            if custody.binding is not None:
                resolved, guard = write_intake_guard.bound_recorded(
                    vault_root, custody, leaf, dead_claim=attempt.claim_key is not None,
                )
                return target, guard, resolved
            if custody.names_only_its_container:
                # The add can land under another name of its page (`_settle_resend`).
                return target, None, write_intake_bound_target.page_key(Path(vault_root), custody.target_values(leaf)[0])
            resolved = None
            if custody.profile is not None and custody.values is None:
                if target is None or target[1] is None:
                    return target, None, None
                resolved = target[0], target[1]
            return target, write_intake_guard.recorded(vault_root, custody, leaf), resolved
    except request_budget.ReadBudgetExhausted:
        log.debug("a kept row's target was not read within its share of the kept write's bound")
    except Exception:  # noqa: BLE001 - a read failure still keeps the input
        log.debug("a kept row's target or guard could not be read", exc_info=True)
    return target, None, None


def capture(vault_root: Any, command: Any, leaf: Mapping[str, Any], *, settling: bool = False) -> Capture | None:
    """The input of a covered save that the intake may keep, or None where it keeps nothing.

    None for a call inside an intake replay or a redeem (its own row is the entry), a caller whose
    authority the intake may not replay (a delegated session has no stored principal, so no scope),
    a read-only vault, and a call that is no covered save. `settling` reads a committed save's identity to
    settle the rows it answers: a replay runs under the login that sent it, so its commit settles like an inline one.
    """
    from . import serving_vault, write_intake, write_intake_access
    from .commands import save_custody
    from .governance import principal as principal_module
    from .governance.egress import is_vault_root

    if (write_intake._REPLAY.get() is not None and not settling) or serving_vault.read_only(vault_root):  # noqa: SLF001
        return None
    if write_intake._REDEEM.get() is not None:  # noqa: SLF001
        return None  # a redeem's outcome is written onto its own row
    if not is_vault_root(vault_root):
        return None
    principal = write_intake.principal_record(principal_module.current_principal())
    if principal is None or not write_intake_access.scopes(principal):
        return None
    if isinstance(leaf.get("upload"), Mapping):
        # A save's `upload={path}` only issues a send ticket and the save runs when the file arrives, so a refused
        # call has no input to redeem. imports.file's `upload` is a token string and stays a covered input.
        return None
    custody = save_custody(command, leaf)
    if custody is None:
        return None
    try:
        form, stored, tool = _stored_call(command, leaf)
    except ValueError:
        # An edit the surface cannot read is no save to keep: the leaf refuses it with its own error.
        return None
    row_field = _row_field(custody, form, tool)
    return Capture(
        command=command.name, arguments=stored, form=form, tool=tool, principal=dict(principal),
        surface=write_intake.surface_record(), scope=write_intake_access.recorded_scope(principal),
        title=write_intake._stored_title(leaf, command), attempt=uuid.uuid4().hex,  # noqa: SLF001
        fill=row_field if custody.names_row_by_key_alone(leaf) else None, row_field=row_field,
    )


def _row_field(custody: Any, form: ArgumentForm, tool: str | None) -> str | None:
    """The redeem override that names the row of a collection row's edit; None for every other save.

    A row's stored call spells it in the tool's own words (`WireTool` routes carry the leaf-to-wire names).
    """
    if custody.profile is None or not any(guard.reading == "item_ref" for guard in custody.guard):
        return None
    if form == "wire":
        from .public_tools import TOOLS

        wire_tool = TOOLS.get(tool or "")
        if wire_tool is not None:
            return wire_tool.wire_field("item_id")
    return "item_id"


def _keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: BaseException,
               resend: Callable[[], str | None] | None = None) -> Exception | None:
    """Keep one exit's input. A refusal that is no certain, uncommitted one of the owner's own keeps nothing:
    a committed or unknown outcome, a login the service could not verify
    (an authority refusal), a refusal that wrote a held candidate, a busy answer whose leaf wrote nothing. Returns the refusal to answer
    with in place of `error`, if any."""
    from . import cli_ops, write_intake, write_intake_held, writer_lease

    if getattr(error, "kept", None) is not None or not isinstance(error, Exception):
        return None
    if getattr(error, "nothing_to_keep", False) is True:
        return None
    refusal = cli_ops.public_refusal(error)
    ended = _ended(command, leaf, error, refusal)
    if ended == "unclear":
        answer = writer_lease.unclear_outcome_error(error, refusal)
        _settle_unknown(vault_root, command, leaf, answer, cli_ops.public_refusal(answer) or {})
        if getattr(answer, "kept", None) is None:
            answer.message = f"{_NOT_CONFIRMED_LEAD} {answer.message}"  # no kept part carries the lead
        return answer
    if ended == "refused":
        error.refused_before_commit = True  # type: ignore[attr-defined]
        refusal = cli_ops.public_refusal(error)
    if refusal is not None and refusal.get("code") == OUTCOME_UNKNOWN:
        _settle_unknown(vault_root, command, leaf, error, refusal)
        return None
    if (partial := _partial(error)) is not None:
        return _keep_partial(vault_root, command, leaf, partial)
    if refusal is None or _committed(refusal) is not False or write_intake.refuses_login(error):
        return None
    held = refusal.get("held")
    if isinstance(held, Mapping) and held.get("held_id"):
        return
    captured = capture(vault_root, command, leaf)
    if captured is not None:
        captured = replace(captured, resend_claim=_resend_claim(resend))
        attempt = captured.attempted(refusal)
        kept = write_intake_held.keep(Path(vault_root), attempt, resend_claim=captured.resend_claim)
        mark(error, kept, fill=attempt.fill)


def _ended(command: Any, leaf: Mapping[str, Any], error: Exception, refusal: Mapping[str, Any] | None,
           ) -> Literal["refused", "unclear"] | None:
    """How an error that states no reliable commit state ended a covered save; None where the error's own answer stands.

    An error without a public code is a bug, a disk error or a conflict that a leaf raised as a plain exception. Before
    the commit gate (`write_intake.mark_replay_reached_commit`) nothing was written, so it is a refusal. After it, with
    no commit proven, nobody can tell. An incomplete rollback states `committed: false`, but files of its batch may
    remain, so nobody can tell there either.

    A replay's own row records how it ended. A redeem and an open receipt end as unknown even before the gate.
    """
    from . import write_intake, writer_lease
    from .commands import save_custody
    from .governance.authorization_request import (
        AuthorizationContextUnavailable,
        AuthorizationRouteUnclassified,
    )

    rollback = refusal is not None and refusal.get("code") == _ROLLBACK_INCOMPLETE
    if (refusal is not None and not rollback) or write_intake._REPLAY.get() is not None:  # noqa: SLF001
        return None
    if isinstance(error, AuthorizationContextUnavailable | AuthorizationRouteUnclassified):
        return None  # lost authority, which the transport answers itself
    if save_custody(command, leaf) is None:
        return None
    if rollback:
        return "unclear"
    note = writer_lease.commit_note()
    if note is None or note.committed:
        return None
    if note.reached_gate or note.receipt is not None:
        return "unclear"
    return None if write_intake._REDEEM.get() is not None else "refused"  # noqa: SLF001


def _resend_claim(resend: Callable[[], str | None] | None) -> str | None:
    """The claim that the refused call takes when it is sent again; None where it takes none or it cannot be derived."""
    try:
        return None if resend is None else resend()
    except Exception:  # noqa: BLE001 - the input is kept without it, and then only the landed call closes the row
        log.debug("a refused save's claim could not be derived", exc_info=True)
        return None


def _partial(error: Exception) -> Exception | None:
    """The refusal of a capture that stored some of its files, which says `committed: null`.

    The dispatch reports a refusal raised after a commit as an uncertain outcome
    (`writer_lease._PostCommitOutcomeUncertain`). A capture's own refusal is exact: its staged files
    say which it stored (`write_intake_pins.stored`).
    """
    from . import cli_ops, write_intake_pins, writer_lease

    if not write_intake_pins.stored():
        return None
    uncertain = isinstance(error, writer_lease._PostCommitOutcomeUncertain)  # noqa: SLF001
    cause = error.__cause__ if uncertain else error
    refusal = cli_ops.public_refusal(cause) if isinstance(cause, Exception) else None
    if refusal is None and isinstance(error, writer_lease._PartialResultLost) and error.details.get("unapplied") is None:  # noqa: SLF001
        # A fault that is no refusal, such as a store lock lost after a file committed, names no part it left out. The
        # staged files still say which were stored, so the rest is kept as for a refusal: a file that did commit
        # comes back `already_stored` when the kept save runs.
        return error
    if refusal is None or _committed(refusal) is not None:
        return None
    return cause


def _keep_partial(vault_root: Any, command: Any, leaf: Mapping[str, Any],
                  error: Exception) -> Exception | None:
    """A capture that stored some files and was then refused: the row keeps the rest.

    It records each stored file, and its stored call sends only the files not stored. A resend
    of the whole call that lands closes it (`keep_with_files`). Returns the marked refusal.
    """
    from . import cli_ops, write_intake, write_intake_pins

    stored = write_intake_pins.stored()
    captured = capture(vault_root, command, leaf)
    if captured is None or write_intake.refuses_login(error):
        return None
    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    rest, total = write_intake_pins.without_stored(captured.arguments, stored, declared)
    if total <= len(stored):
        return None  # every file is stored: nothing is left to send
    attempt = replace(captured.attempted(cli_ops.public_refusal(error) or {}), arguments=rest)
    kept = keep_with_files(Path(vault_root), attempt, saved=[dict(file.receipt) for file in stored],
                           sent=captured.arguments)
    mark(error, kept, fill=attempt.fill, partly=(len(stored), total))
    return error


def _settle_unknown(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: Exception,
                    refusal: Mapping[str, Any]) -> None:
    """`MUTATION_OUTCOME_UNKNOWN` at the seam: the target check, else a `failed` row marked outcome unknown.

    A match is inferred applied and keeps the arguments, since it does not prove this attempt wrote them. Either way
    the reply leads with "Not confirmed:", and no redeem runs for it: the save may already have landed.
    """
    from . import writer_lease

    captured = capture(vault_root, command, leaf)
    if captured is None:
        return  # a call that the intake cannot keep keeps its fail-closed claim and its text
    note = writer_lease.commit_note()
    if note is not None and note.receipt is not None:
        # The save's open receipt holds the call already, and settles it.
        mark(error, Keeping(note.receipt), unconfirmed=captured.title or "", read_first=read_first_of(command, leaf))
        return
    resend_claim = note.claim if note is not None else None
    keeping, inferred, read_first = _keep_unknown(
        vault_root, command, leaf, captured, refusal, claim_key=getattr(error, "claim_key", None), resend_claim=resend_claim,
    )
    # "" names the save's target: an untitled save is read there (`write_intake_settle.named`).
    mark(error, keeping, unconfirmed=captured.title or "", inferred=inferred, read_first=read_first)


def _keep_unknown(vault_root: Any, command: Any, leaf: Mapping[str, Any] | None, captured: Capture, refusal: Mapping[str, Any], *,
                  claim_key: str | None, resend_claim: str | None, told: bool = True) -> tuple[Keeping, bool, bool]:
    """Keep a save whose outcome nobody can tell: its row, whether the target infers it applied, whether it is read-first."""
    from . import request_budget, write_intake, write_intake_held, write_intake_target
    from .commands import save_custody

    custody = save_custody(command, leaf) if leaf is not None else None
    read_first = read_first_of(command, leaf)
    inferred = False
    # With no caller to wait for it, the read can run on the store's request thread, so it gets the short bound.
    bounded = nullcontext() if told else request_budget.checking(request_budget.ReadCheckpoint(
        request_budget.RequestBudget(seconds=WRITE_BOUND_SECONDS), bound_store_reads=True))
    try:
        with bounded:
            inferred = custody is not None and write_intake_target.check(vault_root, custody, leaf) == "match"
    except request_budget.ReadBudgetExhausted:
        if told:
            raise
        log.debug("an abandoned save's target was not read within its bound")
    attempt = captured.attempted(
        refusal, state=write_intake.APPLIED if inferred else write_intake.FAILED, told=told,
        outcome={"inferred": True} if inferred else {"outcome_unknown": True},
        # The call's claim names the row, so the call's next identical call finds it (`claim_hold`).
        claim_key=claim_key,
    )
    attempt = replace(attempt, ending=True, read_first=None if inferred else read_first)
    return write_intake_held.keep(Path(vault_root), attempt, resend_claim=resend_claim), inferred, read_first



#: The index of the call digests of queued saves that failed, so a save that lands finds its own earlier failure. It is
#: created with the first digest written, so a store with no such row never carries it.
_FAILED_CALL_INDEX = "intake_failed_call"
#: The rows that one landed save may close in one pass; the kept caps bound the kept rows already.
_SUPERSEDE_LIMIT = 64


def record_failed_call(vault_root: Path, command: str, arguments: Mapping[str, Any], intake_id: str) -> None:
    """Record the digest of the call of a queued save that ended failed, with no effect or an unknown one.

    The same call sent again and applied then clears the row from the notice (OpenSpec settle-unknown-save-outcomes,
    decision 6). A corrected call clears nothing: only the person's dismissal ends that row.
    """
    try:
        with _transaction(vault_root, time.monotonic() + WRITE_BOUND_SECONDS, prepare=True) as conn:
            record_call(conn, arguments, intake_id)
    except Exception:  # noqa: BLE001 - an unrecorded row stays open for its owner, as it did before
        log.warning("a failed queued save's call could not be recorded: command %s, intake %s",
                    command, intake_id, exc_info=True)


def record_call(conn: sqlite3.Connection, arguments: Mapping[str, Any], intake_id: str) -> None:
    """`record_failed_call` in the caller's write transaction."""
    from . import write_intake

    conn.execute(
        f"CREATE INDEX IF NOT EXISTS {_FAILED_CALL_INDEX} ON intake(resend_digest) "
        f"WHERE state = '{write_intake.FAILED}' AND kept_custody = 0 AND superseded_at IS NULL "
        "AND resend_digest IS NOT NULL")
    conn.execute(
        "UPDATE intake SET resend_digest = ? WHERE id = ? AND state = ? AND kept_custody = 0",
        (digest(arguments), intake_id, write_intake.FAILED),
    )


def failure_target(vault_root: Path, name: str, arguments: Mapping[str, Any],
                   principal: Mapping[str, Any]) -> tuple[str, str, str] | None:
    """The scope and exact target key of a queued save that failed, for a later save of its target to name it.

    Read when the failure is written, never at acceptance: the key may read a Records collection, and acceptance
    runs inside the caller's answer budget. None where the save names no target, its login has no scope, or the
    key cannot be read in time. Never raises.
    """
    from . import commands, request_budget, write_intake, write_intake_access, write_intake_target
    from .governance.principal import request_scope

    if not write_intake_access.scopes(principal):
        return None  # an invalid scope matches no later caller
    check = request_budget.ReadCheckpoint(
        request_budget.RequestBudget(seconds=_FAILURE_KEY_SECONDS), bound_store_reads=True,
        parent=request_budget.current_checkpoint(),
    )
    try:
        command = write_intake.command_named(name)
        custody = None if command is None else commands.save_custody(command, arguments)
        # An append's target is its container, such as a page or a collection: a later save there says nothing
        # about whether this content landed. The values are `operation_entries.EffectKind`, a closed set.
        if custody is None or custody.effect == "append":
            return None
        with request_scope(write_intake.restore_principal(principal)), request_budget.checking(check):
            key = write_intake_target.key(vault_root, custody, arguments, for_resend=True)
    except request_budget.ReadBudgetExhausted:
        return None
    except Exception:  # noqa: BLE001 - a failure without a key stays listed as not confirmed
        log.debug("a failed queued save's target key could not be read", exc_info=True)
        return None
    if key is None or key[1] is None:
        return None
    return write_intake_access.recorded_scope(principal), key[0], key[1]


def record_failure_target(conn: sqlite3.Connection, intake_id: str, generation: int,
                          target: tuple[str, str, str]) -> None:
    """Key the failed row `intake_id` in the caller's write transaction, once its failure is final.

    A failure that proves nothing committed takes the key (`_answerable_failure_sql`), and so does one whose effect is
    unknown, so that a later save of its target makes it read-first (OpenSpec settle-unknown-save-outcomes, decision
    3). A store whose kept columns are not installed yet keeps the failure unkeyed.
    """
    from .write_intake_access import unresolved_effect_sql

    try:
        _install_later_save(conn)
        conn.execute(
            "UPDATE intake SET scope = ?, target_collection = ?, target_item = ? "
            f"WHERE id = ? AND generation = ? AND kept_custody = 0 "
            f"AND ({_answerable_failure_sql()} OR {unresolved_effect_sql()})", (*target, intake_id, generation),
        )
    except sqlite3.OperationalError:
        log.debug("a failed queued save could not be keyed by its target", exc_info=True)


def classify_unresolved(conn: sqlite3.Connection, intake_id: str, generation: int, read_first: bool,
                        now: float) -> None:
    """Store the read-first mark of a queued row that just ended, in the caller's write transaction, where its effect
    is unknown (OpenSpec settle-unknown-save-outcomes, decision 3). A store that has not taken the column at start
    keeps no mark: the sweep classifies the row later."""
    from .write_intake_access import unresolved_effect_sql

    # A new unresolved finish needs fresh claim evidence for its replay generation.
    try:
        conn.execute(
            "UPDATE intake SET read_first = ?, claim_read_at = NULL, "
            "read_first_at = CASE WHEN ? THEN ? ELSE read_first_at END "
            f"WHERE id = ? AND generation = ? AND {unresolved_effect_sql()}",
            (int(read_first), read_first, now, intake_id, generation),
        )
    except sqlite3.OperationalError:
        log.debug("an unknown queued save could not be classified", exc_info=True)


def forget_later_save(conn: sqlite3.Connection, seq: int) -> None:
    """Clear the later-save mark of the row at `seq`, in the caller's write transaction, when it queues again."""
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = ?",
                    (LATER_COUNTS,)).fetchone() is not None:
        conn.execute("UPDATE intake SET later_save_at = NULL WHERE seq = ?", (seq,))


def settle_resend(vault_root: Any, command: Any, leaf: Mapping[str, Any],
                  result: Mapping[str, Any] | None = None, *, already_stored: int | None = None) -> str | None:
    """A covered save committed: settle the open kept rows it answers (decision 15).

    The open `kept` row of the same call, scope and command closes as applied, and its arguments go,
    since the save it would redeem has landed. A queued failure of the same call closes the same way, whichever login
    of the registration sent it, when the caller may read stored details. Other `kept` or `not_landed` rows of the
    same scope and target are superseded. They keep their arguments and stay redeemable, and leave the agent's open
    saves. A queued save of the same scope and target that failed with nothing committed is marked `later_save_at`:
    it stays failed and listed, and its entry names the later save. Each lookup is an indexed seek, and only a hit
    takes the write. A miss leaves the row open for the owner.

    An unknown save of the same call closes the same way, and an unknown save of any scope whose target this save
    wrote becomes read-first. Returns the title for the second-copy sentence ("" names the target) when a closed
    unknown save added content (OpenSpec settle-unknown-save-outcomes, decisions 3 and 6), else None.

    `already_stored`: the save wrote nothing, because the vault held that many files of it already. When these are all
    its files, it settles the rows of the same call and the rows whose files are among them, and no other.
    """
    context: dict[str, Any] = {}
    try:
        return _settle_resend(Path(vault_root), command, leaf, result, context, already_stored)
    except Exception:  # noqa: BLE001 - settling never changes the save that committed
        command_name = getattr(command, "name", str(command))
        intake_ids = ",".join(context.get("intake_ids", ())) or "unknown"
        log.warning("a resent save's kept row could not be settled: command %s, intake %s",
                    command_name, intake_ids, exc_info=True)
        return None


def _failed_by_call(conn: sqlite3.Connection, leaf: Mapping[str, Any], command: str, scope: str,
                    registration: tuple[str, str] | None) -> list[tuple[str, str, bool]]:
    """The queued failures of the registration whose own call is `leaf`, as (id, scope of the login that sent it,
    whether its effect is unknown).

    A call is its command with its arguments: matching the arguments' digest alone would let a resend under one
    command close another command's failure that carried the same arguments. The command filters inside the
    digest's indexed seek, so the index stays the seek. The digest index holds only failures that recorded one,
    so a store with none has no such index, which is no fault. The registration's scope range filters inside the
    read's own limit, so a run of matching failures of other registrations cannot crowd the caller's own out of it.
    """
    from . import write_intake, write_intake_access

    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                    (_FAILED_CALL_INDEX,)).fetchone() is None:
        return []
    low, high = registration if registration is not None else (scope, scope + "\0")
    scope_sql = write_intake_access.receipt_scope_sql("intake")
    return [
        (row["id"], row["scope"], bool(row["unresolved"])) for row in conn.execute(
            f"SELECT id, scope, unresolved FROM (SELECT id, {scope_sql} AS scope, "
            f"{write_intake_access.unresolved_effect_sql()} AS unresolved FROM intake "
            f"INDEXED BY {_FAILED_CALL_INDEX} WHERE resend_digest = ? AND command = ? "
            # A literal state, not a parameter: SQLite uses a partial index only for its own predicate.
            f"AND state = '{write_intake.FAILED}' AND kept_custody = 0 AND superseded_at IS NULL) "
            "WHERE scope >= ? AND scope < ? LIMIT ?",
            (digest(leaf), command, low, high, _SUPERSEDE_LIMIT),
        )
    ]


def _replaced(conn: sqlite3.Connection, vault_root: Path, index: str, same_target: str, values: tuple[Any, ...],
              own_call: tuple[str, str], custody: Any, leaf: Mapping[str, Any],
              wrote: bool) -> tuple[list[str], list[str]]:
    """The ids of the open kept rows of its target that the landed save `leaf` replaces, and of those that it saves.

    A row of the same call is replaced. So is another call's row whose target takes one such save. Any other target
    proves nothing about the row's content, so there the landed save must make its change (`write_intake_carried`). A
    row that holds files needs their bytes in the landed save, whatever its tool. A save that wrote nothing, because
    the vault held its files already, replaces another call's row only by these bytes. It saves a row when it sends
    the row's files and all its other arguments: the same save in a new upload, so that row has nothing left to send.
    """
    from . import write_intake_pins

    # The read before the write also opens a store that no kept write has given the late columns yet.
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    own_digest = "resend_digest" if "resend_digest" in present else "NULL AS resend_digest"
    replaced, saved = [], []
    for row in conn.execute(
        f"SELECT id, command, argument_digest, {own_digest}, argument_form, surface, file_states, error_code "
        f"FROM intake INDEXED BY {index} WHERE {same_target}", values,
    ).fetchall():
        if row["command"] == own_call[0] and own_call[1] in (row["argument_digest"], row["resend_digest"]):
            replaced.append(row["id"])
        elif wrote or write_intake_pins.pinned_ids(row["file_states"]):
            replaces, saves = _makes_its_change(conn, vault_root, row, own_call[0], custody, leaf)
            if replaces:
                (saved if saves else replaced).append(row["id"])
    return replaced, saved


def _makes_its_change(conn: sqlite3.Connection, vault_root: Path, row: sqlite3.Row, landed_command: str, custody: Any,
                      leaf: Mapping[str, Any]) -> tuple[bool, bool]:
    """Whether a landed save of the row's target replaces the row: by the target alone, or only with the row's change.

    The target alone decides only between two saves whose custody says that a later one stands for the earlier one
    (`Custody.replaces_earlier`), such as two creates of one title. Every other target takes many saves, so the change
    decides, for a public call and a grouped one alike. Neither decides over a pinned file: the row holds the only
    copy of its bytes, so the landed save must have stored the same bytes. These bytes are the change of a call that
    fits one route of its tool. The second answer is whether the landed save also holds the whole change of such a row.
    """
    from . import commands, observe_memory, write_intake_carried, write_intake_pins
    from .command_surface import resolve_command
    from .public_tools import TOOLS

    files = write_intake_pins.kept_contents(vault_root, row["file_states"])
    if files is None:
        return False, False
    declared = write_intake_pins.parameters(landed_command, "leaf", None)
    landed = write_intake_pins.stored_contents()
    if not {data for named in files.values() for data in named} <= {data for named in landed.values() for data in named}:
        return False, False
    tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool") if row["argument_form"] == "wire" else None
    stored = conn.execute("SELECT arguments FROM intake WHERE id = ?", (row["id"],)).fetchone()["arguments"]
    arguments = json.loads(stored) if stored is not None else {}
    one_route = tool not in TOOLS or TOOLS[tool].selected_route(arguments) is not None
    kept_leaf = _leaf_of(row["command"], arguments, row["argument_form"] or "leaf", tool)
    command = resolve_command(row["command"], commands.product_commands_for("mcp"))
    # A row without its input still has the custody of a command that makes one kind of save.
    kept_leaf = kept_leaf or {}
    kept_custody = None if command is None else commands.save_custody(command, kept_leaf)
    if kept_custody is None:
        return one_route and bool(files), False
    by_target = one_route and (bool(files) or kept_custody.replaces_earlier and custody.replaces_earlier
                               and kept_custody.target == custody.target)
    if not files and (by_target or row["command"] != landed_command):
        return by_target, False  # another command saves something else, also from the same arguments
    if tool in TOOLS:
        # The landed call holds the tool's own translation, which spells the links and the reviewed decision another way.
        reached, translated = _translated(TOOLS[tool], arguments)
        kept_leaf = translated if translated is not None and reached == row["command"] else kept_leaf
    if files:
        leaf = write_intake_pins.by_contents(leaf, landed, declared)
        kept_leaf = write_intake_pins.by_contents(
            kept_leaf, files, write_intake_pins.parameters(row["command"], "leaf", None))
    whole = write_intake_carried.carries(
        custody, leaf, kept_custody, kept_leaf, observe_memory.refused_arguments(row["error_code"]))
    return by_target or whole, bool(files) and whole


#: A kept row whose call takes a claim when it is sent again, also one that a later save replaced. A row that holds
#: files is left out: the claim names a file by its link and the row by its bytes, and the same link can serve other
#: bytes to the call that landed.
_LANDABLE = (f"state = '{KEPT}' AND kept_custody = 1 AND resend_claim IS NOT NULL AND file_states IS NULL")


def settle_landed(vault_root: Path, idempotency: Any) -> int:
    """Close each open kept row whose own call has landed since its last refusal; returns how many.

    The landed call closes its row itself (`settle_resend`), but only within a short bound and only while its process
    lives. A row that it missed stayed open for good, so a saved save was named as failed and a redeem wrote it again.
    The evidence is the claim of the same call by the same caller once it proves a whole landing, never the target or
    the content. It lasts for the claim's retry window; the sweep runs many times in that window
    (`write_intake_sweep`). A landing before the row's last refusal is another save, and a call that takes no claim
    leaves its row open. So does a landing whose lost answer could have named a text of a file as left out.
    A call that landed through the queue is proven by its own row in the intake (`_landed_in_queue`).
    """
    from . import write_intake

    where = f"{_LANDABLE} AND superseded_at IS NULL"
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            if not _names_resend_claims(conn):
                return 0
            rows = conn.execute(f"SELECT {_LANDING_COLUMNS} FROM intake INDEXED BY intake_kept_grace "
                                f"WHERE {where}").fetchall()
            queued = {row["id"]: found for row in rows
                      if (found := _landed_in_queue(vault_root, conn, row, idempotency)) is not None}
    except FileNotFoundError:
        return 0  # no store: nothing was ever kept here
    landed = idempotency.landed([row["resend_claim"] for row in rows]) if rows else {}
    closing = [(row["id"], *landed[row["resend_claim"]]) for row in rows if row["resend_claim"] in landed]
    closing += [(intake_id, landed_at, answered) for intake_id, (stands, landed_at, answered) in queued.items()
                if stands == "applied"]
    if not closing:
        return 0
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    with write_intake._write(vault_root, deadline=deadline) as conn:  # noqa: SLF001
        return sum((answered or not files_sent(conn, intake_id)[1])
                   and _close_as_landed(conn, intake_id, f"{where} AND updated_at <= ?", (landed_at,)) is not None
                   for intake_id, landed_at, answered in closing)


#: What a landing of a kept row's own call is looked up by.
_LANDING_COLUMNS = "id, resend_claim, command, scope, updated_at"


def _landed_in_queue(vault_root: Path, conn: sqlite3.Connection, row: Mapping[str, Any],
                     idempotency: Any) -> tuple[str, float, bool] | None:
    """How the call of the kept `row` landed through the queue since the row's last refusal, as a claim's standing.

    A queued save runs under a key of its own, so the claim of its call never proves it. Its applied row does: the
    queue files it under the identity of the call. An edit is filed under the JSON that came, which that identity does
    not cover, so its payload is compared through the claim of its replay. A row that a later check settled proves
    only that its save landed at some time after it was accepted, and one settled by its target alone proves no save.
    """
    from . import write_intake, write_intake_access, write_intake_unknown, writer_lease
    from .mutation_terminal import answers_for_its_files, input_not_recorded

    payload, _, _key = row["resend_claim"].partition(":")
    applied = f"state = '{write_intake.APPLIED}' AND id != ? AND finished_at > ?"
    columns = "id, outcome, accepted_at, finished_at, principal, generation"
    since = (row["id"], row["updated_at"])
    found = [(each, each["finished_at"]) for each in conn.execute(
        f"SELECT {columns} FROM intake WHERE origin = ? AND {applied}",
        (writer_lease.intake_key_of(row["resend_claim"]), *since))]
    if not found and row["command"] == "edit_memory":
        claims = {}
        for each in conn.execute(f"SELECT {columns} FROM intake WHERE command = ? AND origin IS NOT NULL AND {applied}",
                                 (row["command"], *since)):
            try:
                principal = json.loads(each["principal"])
                if write_intake_access.recorded_scope(principal) != row["scope"]:
                    continue
                own = write_intake_unknown.claim_keys(vault_root, each["id"], each["generation"], principal, None)
            except (ValueError, TypeError, AttributeError, KeyError):
                continue  # a damaged row proves nothing
            claims.update({f"{payload}:{key}": each for key in own})
        found = [(claims[claim], landed_at) for claim, (stands, landed_at, _) in
                 (idempotency.standings(list(claims)).items() if claims else ()) if stands == "applied"]
    for each, landed_at in sorted(found, key=lambda one: one[1], reverse=True):
        outcome = json.loads(each["outcome"]) if each["outcome"] else {}
        outcome = outcome if isinstance(outcome, Mapping) else {}
        by_target = bool(outcome.get("inferred"))
        settled = by_target or outcome.get("settled_by_claim") or outcome.get("settled_by_resend") or outcome.get("swept")
        if landed_at <= row["updated_at"] or (settled and each["accepted_at"] <= row["updated_at"]):
            continue
        if input_not_recorded(outcome):
            return "partial", landed_at, True
        return "unknown" if by_target else "applied", landed_at, answers_for_its_files(outcome)
    return None


def resent(conn: sqlite3.Connection, intake_id: str, idempotency: Any, vault_root: Path) -> str | None:
    """How the row's own call stands where it was sent again, in the write transaction of a redeem that would send it.

    "applied" once it landed whole since the row's last refusal, and then this closes the row, as `settle_landed`
    does. "open" while it may still run. "partial", "owed" or "unknown" where it may have written since that refusal
    (`IdempotencyStore.dead_redeem_claim`). None where nothing speaks against the redeem, which also finds the files
    of a landing whose lost answer could have named a text of one as left out. Raises where the claim
    cannot be read, so a redeem sends nothing on a guess. For a row that a later save replaced, the time of that
    save stands in for the refusal's: no column keeps the refusal's own.
    """
    if _waits_in_queue(conn, intake_id):
        return "open"
    row = conn.execute(f"SELECT {_LANDING_COLUMNS} FROM intake WHERE id = ? AND {_LANDABLE}",
                       (intake_id,)).fetchone() if _names_resend_claims(conn) else None
    if row is None:
        return None
    standing = idempotency.standings([row["resend_claim"]]).get(row["resend_claim"])
    if standing is None or standing[0] == "uncommitted" or (standing[0] != "open" and standing[1] < row["updated_at"]):
        standing = _landed_in_queue(vault_root, conn, row, idempotency)
    if standing is None:
        return None
    stands, _since, answered = standing
    if stands == "applied":
        if not answered and files_sent(conn, intake_id)[1]:
            return None
        _close_as_landed(conn, intake_id, _LANDABLE, ())
    return stands


def _waits_in_queue(conn: sqlite3.Connection, intake_id: str) -> bool:
    """Whether the row's own call was sent again and is queued. A queued save takes its claim only when it runs."""
    from . import commands, write_intake, write_intake_access, writer_lease
    from .command_surface import resolve_command

    claim = "resend_claim" if _names_resend_claims(conn) else "NULL"
    row = conn.execute(
        f"SELECT origin, command, scope, {claim} AS claim FROM intake WHERE id = ?", (intake_id,)).fetchone()
    if row is None:
        return False
    waiting = f"state IN ('{write_intake.QUEUED}', '{write_intake.APPLYING}') AND id != ?"
    origin = row["origin"] or (writer_lease.intake_key_of(row["claim"]) if row["claim"] else None)
    if origin is not None and conn.execute(
        f"SELECT 1 FROM intake WHERE origin = ? AND {waiting}", (origin, intake_id)).fetchone() is not None:
        return True
    if row["claim"] is None or row["command"] != "edit_memory":
        return False
    # The queue files an edit under the JSON that came, and its claim covers the normalised form, so compare payloads.
    command = resolve_command(row["command"], commands.PRODUCT_COMMANDS)

    def same(queued: Mapping[str, Any]) -> bool:
        try:
            principal, arguments = json.loads(queued["principal"]), json.loads(queued["arguments"])
            return (write_intake_access.recorded_scope(principal) == row["scope"]
                    and writer_lease.takes_claim(row["claim"], command, arguments))
        except (ValueError, TypeError, AttributeError, KeyError):
            return False  # a damaged row never runs, so it is nobody's resend

    return command is not None and any(same(queued) for queued in conn.execute(
        f"SELECT arguments, principal FROM intake WHERE command = ? AND arguments IS NOT NULL AND {waiting}",
        (row["command"], intake_id)))


def files_sent(conn: sqlite3.Connection, intake_id: str) -> tuple[int, bool]:
    """How many files the save of a kept row sends, and whether it can land without a text or field of one: a page that
    is there already answers for that file (`Custody.finds_copies`)."""
    from . import commands, write_intake_pins
    from .command_surface import resolve_command

    row = conn.execute("SELECT command, arguments, argument_form, surface FROM intake WHERE id = ?",
                       (intake_id,)).fetchone()
    command = resolve_command(row["command"], commands.PRODUCT_COMMANDS)
    declared = write_intake_pins.parameters(row["command"], "leaf", None)
    if command is None or not declared.handles or row["arguments"] is None:
        return 0, False
    leaf = _leaf_of(row["command"], json.loads(row["arguments"]), row["argument_form"] or "leaf",
                    (json.loads(row["surface"]) if row["surface"] else {}).get("tool"))
    custody = commands.save_custody(command, leaf) if leaf is not None else None
    sent = len(write_intake_pins.files_sent(leaf, declared)) if leaf is not None else 0
    return sent, bool(sent and custody is not None and custody.finds_copies)


def _names_resend_claims(conn: sqlite3.Connection) -> bool:
    """Whether the store has the column yet: a store from an older release gets it with its first kept write."""
    return any(row[1] == "resend_claim" for row in conn.execute("PRAGMA table_info(intake)"))


def _close_as_landed(conn: sqlite3.Connection, intake_id: str, where: str,
                     values: tuple[Any, ...]) -> tuple[str, ...] | None:
    """Close the row as applied and drop its input, because its call has landed; None where `where` no longer holds.

    Returns the row's pinned files, which the caller releases after its commit.
    """
    from . import write_intake, write_intake_pins

    now = time.time()
    settled = write_intake._json({"settled_by_resend": True})  # noqa: SLF001
    changed = conn.execute(
        "UPDATE intake SET state = ?, arguments = NULL, error_code = NULL, outcome = ?, "
        f"updated_at = ?, finished_at = ? WHERE id = ? AND {where}",
        (write_intake.APPLIED, settled, now, now, intake_id, *values),
    ).rowcount
    return write_intake_pins.drop(conn, intake_id) if changed else None


def _settle_resend(vault_root: Path, command: Any, leaf: Mapping[str, Any],
                   result: Mapping[str, Any] | None, context: dict[str, Any] | None = None,
                   already_stored: int | None = None) -> str | None:
    from . import write_intake, write_intake_access, write_intake_pins, write_intake_target
    from .commands import save_custody
    from .governance import principal as principal_module

    if not write_intake.store_path(vault_root).exists():
        return None  # a short-lived process with no store: nothing was ever kept here
    captured = capture(vault_root, command, leaf, settling=True)
    if captured is None:
        return None
    # A kept file save is found by its files' bytes, which a retry sends again under new handles.
    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    wrote = already_stored is None
    if not wrote and already_stored != len(write_intake_pins.files_sent(
            leaf, write_intake_pins.parameters(command.name, "leaf", None))):
        return None  # the reply does not account for every file that the call sent
    argument_digest = digest(write_intake_pins.identity(captured.arguments, declared) or captured.arguments)
    # The open kept rows of the same call: a definite refusal, or a save whose outcome is unknown (decision 6).
    where = ("scope = ? AND command = ? AND argument_digest = ? AND state IN (?, ?) AND superseded_at IS NULL "
             f"AND kept_custody = 1 AND (state = '{KEPT}' OR error_code IS '{OUTCOME_UNKNOWN}')")
    values = (captured.scope, captured.command, argument_digest, KEPT, write_intake.FAILED)
    custody = save_custody(command, leaf)
    target = None if custody is None else write_intake_target.key(vault_root, custody, leaf, result, for_resend=True)
    open_target = ("state IN (?, ?) AND scope = ? AND superseded_at IS NULL AND kept_custody = 1 "
                   f"AND {_resendable_target_sql()} = 1")
    open_values = (KEPT, write_intake.FAILED, captured.scope)
    own_call = (captured.command, argument_digest)
    first_row = None if custody is None else write_intake_target.first_row_key(custody, leaf)
    # The lookups of the open kept rows with this save's target: each its index, its condition and its values.
    lookups = [("intake_kept_target", f"target_collection = ? AND target_item = ? AND {open_target}",
                (*found_key, *open_values))
               for found_key in (target, first_row) if found_key is not None and found_key[1] is not None]
    if (custody is not None and (custody.binding == "page" or custody.names_only_its_container)
            and isinstance((page := (result or {}).get("path")), str)):
        # A page answers to its title, its path and an id of each of its versions, so an edit of it or an add to it,
        # which leaves only with its own change, is found by the path too.
        lookups.append(("intake_kept_attempt",
                        "resolved_target = ? AND command = ? AND argument_digest IS NOT NULL "
                        f"AND {open_target}",
                        (write_intake._json((page, "")), captured.command, *open_values)))  # noqa: SLF001
    answered = (f"target_collection = ? AND target_item = ? AND scope = ? AND later_save_at IS NULL "
                f"AND {_answerable_failure_sql()}")
    answered_values = (*(target or ("", "")), captured.scope)
    # The unknown saves of every scope whose target this save wrote: each becomes read-first from now (decision 3).
    # The seeks lead with the target columns, so leaving the scope out keeps them seeks.
    unresolved = write_intake_access.unresolved_effect_sql()
    kept_unknown = ("target_collection = ? AND target_item = ? AND state = 'failed' AND superseded_at IS NULL "
                    f"AND kept_custody = 1 AND {unresolved}")
    queued_unknown = f"target_collection = ? AND target_item = ? AND state = 'failed' AND kept_custody = 0 AND {unresolved}"
    deadline = time.monotonic() + WRITE_BOUND_SECONDS
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            found = conn.execute(f"SELECT id, {unresolved} AS unresolved FROM intake INDEXED BY intake_kept_attempt "
                                 f"WHERE {where} LIMIT ?", (*values, _SUPERSEDE_LIMIT)).fetchall()
            keyed = target is not None and target[1] is not None
            marking = wrote and keyed and (
                conn.execute(f"SELECT 1 FROM intake INDEXED BY intake_kept_target WHERE {kept_unknown} LIMIT 1",
                             target).fetchone() is not None
                or _has_index(conn, FAILED_TARGET_INDEX) and conn.execute(
                    f"SELECT 1 FROM intake INDEXED BY {FAILED_TARGET_INDEX} WHERE {queued_unknown} LIMIT 1",
                    target).fetchone() is not None
            )
            # Decided here, so the write transaction reads no stored call. A row that is kept after this read stays open.
            replacing, saved = [], []
            for lookup in lookups:
                replaced, whole = _replaced(conn, vault_root, *lookup, own_call, custody, leaf, wrote)
                saved += whole
                if replaced:
                    replacing.append((*lookup, replaced))
            # A local owner has no registration: only its own scope.
            failed = _failed_by_call(conn, leaf, captured.command, captured.scope,
                                     write_intake_access.registration_range(captured.scope))
            try:
                answering = wrote and keyed and conn.execute(
                    f"SELECT 1 FROM intake INDEXED BY {FAILED_TARGET_INDEX} WHERE {answered} LIMIT 1",
                    answered_values,
                ).fetchone() is not None
            except sqlite3.OperationalError:
                # A store that has not taken the index yet has no keyed failures; the kept lookups still run.
                log.debug("the failed-save target index is not installed yet", exc_info=True)
                answering = False
    except FileNotFoundError:
        return None  # no store yet: nothing was ever kept here
    if any(scope != captured.scope for _row, scope, _unknown in failed) and not write_intake._stored_details_admitted(  # noqa: SLF001
        vault_root, principal_module.current_principal(), record=False,
    ):
        # Another login's failure is the caller's to clear only where the caller may read what the notice names.
        failed = [(row, scope, unknown) for row, scope, unknown in failed if scope == captured.scope]
    if context is not None:
        rows = [row["id"] for row in found] + saved + [row for row, _scope, _unknown in failed]
        context["intake_ids"] = tuple(rows)
    if not found and not saved and not replacing and not failed and not answering and not marking:
        return None
    pins: tuple[str, ...] = ()
    closed_unknown = False
    with _transaction(vault_root, deadline) as conn:
        now = time.time()
        for row in found:
            closed_pins = _close_as_landed(conn, row["id"], where, values)
            if closed_pins is not None:
                pins += closed_pins
                closed_unknown = closed_unknown or bool(row["unresolved"])
        for intake_id in saved:
            pins += _close_as_landed(conn, intake_id, open_target, open_values) or ()
        for index, same_target, replaced_values, replaced_ids in replacing:
            # A superseded row is `kept`: a `not_landed` row leaves the failed saves with it, and
            # its redeem and owner review read it as every superseded row. The row the resend's own
            # call belongs to is marked so `read` can say it was replaced rather than lost; a row
            # the cap wrote without its input still knows its call by `resend_digest`, and a row
            # written before that column was filled knows it by `argument_digest`.
            conn.execute(
                f"UPDATE intake INDEXED BY {index} SET superseded_at = ?, state = ?, "
                "updated_at = ?, "
                "outcome = json_set(COALESCE(outcome, '{}'), '$.settled_by_resend', json('true')) "
                f"WHERE {same_target} AND command = ? AND (resend_digest = ? OR argument_digest = ?)",
                (now, KEPT, now, *replaced_values, captured.command, argument_digest, argument_digest),
            )
            # The own call's rows are superseded already, so `same_target` leaves them out here.
            conn.execute(
                f"UPDATE intake INDEXED BY {index} SET superseded_at = ?, state = ?, "
                f"updated_at = ? WHERE {same_target} AND id IN ({', '.join('?' for _id in replaced_ids)})",
                (now, KEPT, now, *replaced_values, *replaced_ids),
            )
        if failed:
            # The same call has landed, so its failure is closed. A row that another process dismissed or settled
            # since the read is not eligible any more and stays as it is.
            marks = ", ".join("?" for _row in failed)
            closed = {row[0] for row in conn.execute(
                "UPDATE intake SET superseded_at = ?, state = ?, updated_at = ? "
                f"WHERE id IN ({marks}) AND superseded_at IS NULL AND kept_custody = 0 "
                f"AND state = '{write_intake.FAILED}' RETURNING id",
                (now, KEPT, now, *(row for row, _scope, _unknown in failed)),
            ).fetchall()}
            closed_unknown = closed_unknown or any(unknown and row in closed for row, _scope, unknown in failed)
        if answering:
            # The row stays failed with its arguments: the later save may not hold what this one carried.
            conn.execute(f"UPDATE intake INDEXED BY {FAILED_TARGET_INDEX} SET later_save_at = ?, updated_at = ? "
                         f"WHERE {answered}", (now, now, *answered_values))
        if marking:
            # After the closings above, so the own call's unknown rows, now closed, are not marked.
            conn.execute(f"UPDATE intake INDEXED BY intake_kept_target SET read_first = 1, read_first_at = ? "
                         f"WHERE {kept_unknown}", (now, *target))
            if _has_index(conn, FAILED_TARGET_INDEX):
                conn.execute(f"UPDATE intake INDEXED BY {FAILED_TARGET_INDEX} SET read_first = 1, read_first_at = ? "
                             f"WHERE {queued_unknown}", (now, *target))
    if answering or marking or closed_unknown:
        write_intake._note_failed(vault_root)  # noqa: SLF001 - a reply re-reads the block it words differently now
    write_intake_pins.release(vault_root, pins)
    custody = save_custody(command, leaf)
    # `effect` is `operation_entries.EffectKind`, a closed registry value: only an append or a create adds content.
    adds = custody is not None and custody.effect in ("append", "create")  # nosemgrep: ep-word-membership -- closed EffectKind values
    return (captured.title or "") if closed_unknown and adds and wrote else None


def _has_index(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?", (name,)).fetchone() is not None


@dataclass(frozen=True, slots=True)
class Hold:
    """What an identical call that met its own unknown claim does (`claim_hold`).

    `answer` is the reply to return, or a refusal to raise; None runs the call. `second_copy` titles the save whose
    earlier attempt may have added its content already ("" names its target), or is None.
    """

    answer: Any = None
    second_copy: str | None = None


#: The hold read's wait for the store, in the caller's request; a miss answers busy and runs nothing.
_HOLD_READ_SECONDS = 1.0
#: State and replay identity columns, excluding the stored call.
_HOLD_COLUMNS = "id, seq, state, error_code, kept_custody, superseded_at, finished_at, generation, principal"


def claim_hold(vault_root: Any, captured: Capture, claim_key: str, command: Any, *, window: float,
               replay: str | None = None) -> Hold:
    """The intake's answer to a call that the intake can keep when it meets its own unknown claim (decision 2).

    Two reads look for a row that holds the call: the newest row that names the claim, by `claim_key` or by an open
    receipt's `replay_key`, and the kept rows of the same call in the claim's client registration (a local owner
    has none, so its own scope). A read-first row within its window answers "Not sent again", an applied row within
    the call's window from its settlement answers "Saved", and a claim that may still commit answers "Not confirmed
    yet". Any other row, or none, runs the call. The call's reply then names a possible second copy when the save adds
    content, unless every row found has a known outcome. A read that cannot finish answers busy and runs nothing.
    `replay` is the row of a queued call that asks in its turn: it holds nothing itself, and it waits while another
    claim may still commit.
    """
    from . import write_intake, write_intake_access, write_intake_unknown

    root = Path(vault_root)
    call_digest = _call_digest(captured)
    unresolved = write_intake_access.unresolved_effect_sql()
    now = time.time()
    deadline = time.monotonic() + _HOLD_READ_SECONDS
    try:
        with write_intake._store(root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            if not ready(conn):
                return Hold(None, captured.title or "" if _adds(command, captured) else None)
            columns = f"{_HOLD_COLUMNS}, {unknown_columns(conn)}{unresolved} AS unresolved"
            present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
            named = list(conn.execute(f"SELECT {columns} FROM intake INDEXED BY intake_claim_key "
                                      "WHERE claim_key = ? ORDER BY seq DESC LIMIT 1", (claim_key,)))
            if "replay_key" in present:
                named += conn.execute(f"SELECT {columns}, replay_key FROM intake WHERE replay_key = ? AND id IS NOT ? "
                                      "ORDER BY seq DESC LIMIT 1", (claim_key, replay)).fetchall()
            else:
                named = [{**dict(row), "replay_key": None} for row in named]
            named = sorted(named, key=lambda row: -row["seq"])[:1]
            low, high = _same_sender(captured)
            kept = conn.execute(
                f"SELECT {columns} FROM intake INDEXED BY intake_kept_attempt WHERE scope >= ? AND scope < ? "
                "AND command = ? AND argument_digest = ? AND superseded_at IS NULL AND kept_custody = 1 "
                "ORDER BY seq DESC LIMIT ?",
                (low, high, captured.command, call_digest, _SUPERSEDE_LIMIT),
            ).fetchall()
            rows = {row["id"]: row for row in [*named, *kept]}
            scopes = write_intake_access.scopes(captured.principal)
            owned_refs = {
                row["id"] for row in rows.values()
                if row["unresolved"] and (row["read_first"] or row["read_first_mark"] is None)
                and write_intake_access.exact_lookup_matches(conn, row, captured.principal, scopes)
            }
    except FileNotFoundError:
        rows, owned_refs = {}, set()
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
        raise _hold_unreadable() from error
    title = captured.title or ""
    for row in rows.values():
        if row["state"] == write_intake.APPLIED and (row["finished_at"] or 0.0) + window > now:
            return Hold(already_landed_answer())
        if not row["unresolved"] or row["superseded_at"] is not None:
            continue
        if not row["kept_custody"]:
            try:
                keys = tuple(key for key in write_intake_unknown.claims_of(root, row, deadline=deadline)
                             if key != claim_key)
                if keys and write_intake_unknown.stands(root, keys, deadline)[0] == "open":
                    if replay is not None:
                        raise _hold_unreadable()
                    return Hold(not_confirmed_yet(title))
            except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
                raise _hold_unreadable() from error
        if row["read_first_mark"] is None:
            held = write_intake_unknown._classify_met(  # noqa: SLF001 - share legacy classification with the queue
                root, row, now=now, window=window, deadline=deadline,
            )
            if held == "open":
                raise _hold_unreadable()
            if held == "settled":
                try:
                    with write_intake._bounded_receipt_snapshot(  # noqa: SLF001
                            root, seconds=deadline - time.monotonic()) as conn:
                        settled = conn.execute("SELECT state, finished_at FROM intake WHERE id = ?",
                                               (row["id"],)).fetchone()
                except (OSError, sqlite3.Error, TimeoutError, RuntimeError) as error:
                    raise _hold_unreadable() from error
                if settled is not None and settled["state"] == write_intake.APPLIED:
                    if (settled["finished_at"] or 0.0) + window > now:
                        return Hold(already_landed_answer())
                    continue
                # Another writer changed the row while the earlier call was being classified.
                raise _hold_unreadable()
            read_first = held == "read_first"
        else:
            marked_at = row["read_first_at"]
            read_first = row["read_first"] and marked_at is not None and marked_at + window > now
        if read_first:
            ref = None
            if replay is None and row["id"] in owned_refs:
                from .governance.principal import effective_principal

                write_intake._check_login(effective_principal(), write=True, exact=True, record_delivery=True)
                ref = write_intake.ref_for(row["id"])
            raise held_read_first_refusal(title, ref=ref)
    known = bool(rows) and all(
        row["state"] == write_intake.APPLIED
        or (not row["unresolved"] and row["superseded_at"] is None and row["error_code"] != OUTCOME_UNKNOWN)
        for row in rows.values()
    )
    return Hold(None, title if _adds(command, captured) and not known else None)


def _adds(command: Any, captured: Capture) -> bool:
    """Whether the save adds content, so that a second run could leave a second copy."""
    from .commands import save_custody

    leaf = captured.leaf()
    custody = save_custody(command, leaf) if leaf is not None else None
    # `effect` is `operation_entries.EffectKind`, a closed registry value: only an append or a create adds content.
    return custody is not None and custody.effect in ("append", "create")  # nosemgrep: ep-word-membership -- closed EffectKind values


def already_landed_answer() -> dict[str, Any]:
    """Confirm an earlier save without releasing its stored result."""
    return {"success": True, "committed": True, "replayed": True, "state": "applied",
            "user_summary": "Saved: an identical save already landed."}


def not_confirmed_yet(title: str) -> dict[str, Any]:
    """The answer to an identical call while a claim of its unknown save may still commit: it runs nothing."""
    return {"success": True, "committed": None, "replayed": True, "state": "applying",
            "user_summary": pending_save_summary(title)}


def pending_save_summary(title: str) -> str:
    """Describe a save whose claim may still write."""
    from .write_intake_settle import named

    subject = f"the save of {named(title)}" if title.strip() else "the earlier save"
    return f"Not confirmed yet: {subject} may still finish. Read the target later to check what landed."


def held_read_first_refusal(title: str, *, ref: str | None = None) -> Exception:
    """The answer to an identical call of a read-first save within its window: it runs nothing (decision 3)."""
    from .cli_ops import OpError
    from .write_intake_settle import held_read_first

    first, _, rest = held_read_first(title, owned=ref is not None).partition(". ")
    details: dict[str, Any] = {"committed": False}
    if ref is not None:
        details["kept_diagnostics"] = {"ref": ref}
    error = OpError("SAVE_HELD_READ_FIRST", first, rest, details=details)
    # It ran nothing, and the earlier save keeps its own row: this answer keeps no input.
    error.nothing_to_keep = True  # type: ignore[attr-defined]
    return error


def _call_digest(captured: Capture) -> str:
    """The digest under which a kept row files this call."""
    from . import write_intake_pins

    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    return digest(write_intake_pins.identity(captured.arguments, declared) or captured.arguments)


def _same_sender(captured: Capture) -> tuple[str, str]:
    """The scopes whose kept rows can hold this call: its client registration's, or its own where it has none."""
    from . import write_intake_access

    registration = write_intake_access.registration_range(captured.scope)
    return registration if registration is not None else (captured.scope, captured.scope + "\0")


BEING_REDEEMED = "this kept save is being sent already"


def redeemed_beside(conn: sqlite3.Connection, captured: Capture, since: float) -> bool:
    """Whether a kept row of this call is being redeemed, or its redeem landed after `since`, when the call came.

    The call that came before the redeem ended has not looked for the landed save yet, so it would save it again.
    A row that a later save replaced counts too: it stays redeemable.
    """
    from . import write_intake

    if not ready(conn):
        return False
    same = "scope >= ? AND scope < ? AND command = ? AND argument_digest = ? AND kept_custody = 1"
    values = (*_same_sender(captured), captured.command, _call_digest(captured))
    # A redeem of its own is rare, so the index of the redeem keys holds few rows.
    return conn.execute(f"SELECT 1 FROM intake WHERE state = '{REDEEMING}' AND {same} LIMIT 1",
                        values).fetchone() is not None or conn.execute(
        "SELECT 1 FROM intake INDEXED BY intake_redeem_key WHERE redeem_key IS NOT NULL "
        f"AND state = '{write_intake.APPLIED}' AND finished_at >= ? AND {same} LIMIT 1",
        (since, *values)).fetchone() is not None


def refuse_beside_redeem(vault_root: Any, captured: Capture | None, command: Any, leaf: Mapping[str, Any],
                         since: float) -> None:
    """Refuse a call that would write beside the redeem of its own kept row, once the call holds its claim.

    The redeem marks its row and then reads that claim (`write_intake_redeem._sent_beside`), so one of the two always
    sees the other. A store that is only busy answers busy too; one that cannot be read at all lets no redeem run, so
    the call runs.
    """
    from . import write_intake

    if vault_root is None or not write_intake.store_path(Path(vault_root)).exists():
        return
    captured = captured or capture(vault_root, command, leaf)
    if captured is None:
        return
    try:
        deadline = time.monotonic() + _HOLD_READ_SECONDS
        with write_intake._store(Path(vault_root), mode="read", deadline=deadline) as conn:  # noqa: SLF001
            beside = redeemed_beside(conn, captured, since)
    except FileNotFoundError:
        return
    except Exception as error:  # noqa: BLE001 - told apart below
        if write_intake._store_contention(error):  # noqa: SLF001
            raise answers_now("the earlier attempt of this save could not be checked") from error
        log.warning("write intake could not look for a redeem beside a %s save", captured.command, exc_info=True)
        return
    if beside:
        raise answers_now(BEING_REDEEMED)


def answers_now(message: str) -> Exception:
    """The busy answer of a call that met another attempt of its own save: no wait, no queue and no receipt."""
    error = _hold_unreadable(message)
    error.answers_now = True  # type: ignore[attr-defined]
    return error


def _hold_unreadable(message: str = "the earlier attempt of this save could not be checked") -> Exception:
    from .cli_ops import OpError

    error = OpError("MUTATION_BUSY", message,
                    "Retry shortly with the same call.", details={"status": "retryable", "committed": False})
    error.nothing_to_keep = True  # type: ignore[attr-defined]
    return error


def claims_named(vault_root: Path, keys: Sequence[str]) -> set[str]:
    """The claim keys among `keys` that a `redeeming` row or an open receipt names.

    Those rows own their claims. One indexed read for each, whatever the number of keys. Raises
    where the store cannot be read, so a sweep leaves every claim for its next pass.
    """
    from . import write_intake

    if not keys:
        return set()
    marks = ",".join("?" * len(keys))
    open_states = write_intake._OPEN_STATES  # noqa: SLF001
    open_marks = ",".join("?" * len(open_states))
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        store = write_intake._store(vault_root, mode="read", deadline=deadline)  # noqa: SLF001
        with store as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
            named: set[str] = set()
            if "redeem_key" in columns:
                named.update(row[0] for row in conn.execute(
                    "SELECT redeem_key FROM intake WHERE redeem_key IS NOT NULL "
                    f"AND redeem_key IN ({marks}) AND state = ?", (*keys, REDEEMING)))
            if "replay_key" in columns:
                named.update(row[0] for row in conn.execute(
                    "SELECT replay_key FROM intake WHERE replay_key IS NOT NULL "
                    f"AND replay_key IN ({marks}) AND state IN ({open_marks})",
                    (*keys, *open_states)))
    except FileNotFoundError:
        return set()  # no store: no row names any claim
    return named


def keep_abandoned(vault_root: Any, captured: Capture, error: BaseException, *, claim_key: str | None = None,
                   note: Any = None) -> None:
    """Keep the input of a request whose caller left on `MUTATION_ACKNOWLEDGEMENT_PENDING` and then saw it refused.

    No reply carried the row's reference, so it counts at once (no grace). `note` says how far the request came
    (`writer_lease.commit_note`), which decides what an error without a public code means (`_ended`). Never raises.
    """
    from . import cli_ops, write_intake_held, writer_lease

    try:
        if not isinstance(error, Exception):
            return
        refusal = cli_ops.public_refusal(error)
        rollback = refusal is not None and refusal.get("code") == _ROLLBACK_INCOMPLETE
        if refusal is None or rollback:
            if not rollback and (note is None or note.committed):
                return
            if rollback or note.reached_gate:
                _keep_abandoned_unknown(vault_root, captured, writer_lease.unclear_outcome_error(error, refusal))
                return
            refusal = cli_ops.error_dict(error)
        if _committed(refusal) is not False:
            return
        held = refusal.get("held")
        if isinstance(held, Mapping) and held.get("held_id"):
            return
        write_intake_held.keep(
            Path(vault_root), captured.attempted(refusal, told=False, claim_key=claim_key),
            resend_claim=captured.resend_claim, note=note,
        )
    except Exception:  # noqa: BLE001 - keeping never changes what the request ends with
        log.warning("an abandoned request's input could not be kept", exc_info=True)


def _keep_abandoned_unknown(vault_root: Any, captured: Capture, unknown: Exception) -> None:
    """Keep the input of a request that ended after its caller left where some of it may be stored.

    The target is read as the save's own login, since the completion hook runs outside the call's context.
    """
    from . import cli_ops, commands, write_intake
    from .command_surface import resolve_command
    from .governance.principal import request_scope

    command = resolve_command(captured.command, commands.product_commands_for("mcp"))
    with request_scope(write_intake.restore_principal(captured.principal)):
        _keep_unknown(vault_root, command, captured.leaf(), captured, cli_ops.public_refusal(unknown) or {},
                      claim_key=None, resend_claim=captured.resend_claim, told=False)


def titled(leaf: Mapping[str, Any]) -> str | None:
    """The title the sender gave, never the note or collection a save targets (`Capture.title` falls back to it)."""
    title = leaf.get("title")
    return title if isinstance(title, str) and title.strip() else None


def mark(error: BaseException, keeping: Keeping, *, unconfirmed: str | None = None, inferred: bool = False,
         fill: str | None = None, partly: tuple[int, int] | None = None, queued: bool = False,
         read_first: bool = False, overrides: Mapping[str, Any] | None = None) -> None:
    """Attach what was kept to the refusal, for every surface's reply (`cli_ops.public_refusal`).

    No fate sentence names the kept reference: `kept` carries it, so an agent does not repeat it to the person.

    `unconfirmed` titles the save whose outcome nobody knows ("" names its target). Its reply leads "Not confirmed:",
    gives the step that `read_first` picks (`write_intake_settle.unknown_step`), and gives no redeem: the save may
    already have landed. Its remediation is that step, so the reply never says that every identical retry fails. A
    save that no row holds gets the step without its settlement. `fill` names the redeem override
    that the agent fills with the row's current id, or is `NO_REDEEM` (`Capture.filled`). `partly` counts the stored
    files of a partly saved capture, of all its files: its reply leads "Partly saved:". `queued` marks a save that is
    accepted and has not run: its reply says it is queued and not saved yet, with the queued state. `overrides` are those
    of the refused redeem that this reply offers again (`redeem_call`).
    """
    from . import write_intake

    if partly is not None:
        lead = f"Partly saved: {partly[0]} of {partly[1]} files are saved."
        error.kept_lead = lead  # type: ignore[attr-defined]
        diagnostics = {"files_saved": partly[0], "files": partly[1]}
        if keeping.intake_id is not None:
            ref = write_intake.ref_for(keeping.intake_id)
            error.kept = _retry(ref, fill, overrides)  # type: ignore[attr-defined]
            error.kept_fate = _kept_is("The other files are")  # type: ignore[attr-defined]
            error.kept_diagnostics = {**diagnostics, "kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        else:
            error.kept = "unavailable" if keeping.not_kept == "unavailable" else "not_kept"  # type: ignore[attr-defined]
            because = "" if keeping.not_kept == "unavailable" else f", because {_because(keeping.not_kept)}"
            error.kept_fate = f"The other files were not kept{because}. Send only those files again."  # type: ignore[attr-defined]
            error.kept_diagnostics = {**diagnostics, "not_kept": keeping.not_kept}  # type: ignore[attr-defined]
        return
    if getattr(error, "busy_answer", False):
        _mark_busy(error, keeping, fill, overrides)
        return
    if queued and keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept_lead = _NOT_CONFIRMED_LEAD  # type: ignore[attr-defined]
        error.kept = {"ref": ref}  # type: ignore[attr-defined]
        error.kept_fate = (  # type: ignore[attr-defined]
            "Your save is queued, not saved yet: it applies only if its login is confirmed when it runs. Read its "
            "receipt with the reference in `kept` once the login can be checked.")
        error.kept_diagnostics = {"kept_state": write_intake.QUEUED, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        return
    unknown = unconfirmed is not None
    if unknown:
        from .write_intake_settle import SETTLE_CALL, named, unknown_step

        error.kept_lead = _NOT_CONFIRMED_LEAD  # type: ignore[attr-defined]
        step = unknown_step(unconfirmed, read_first=read_first, kept=keeping.intake_id is not None)
        # The generic remediation says that every identical retry fails, which no longer holds here (decision 7).
        error.remediation = step  # type: ignore[attr-defined]
    if keeping.intake_id is not None and unknown:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = {"ref": ref}  # type: ignore[attr-defined]
        found = f"{named(unconfirmed)} appears to be there." if inferred else step
        # The step names the settlement, and its `ref` is in `kept`, not in the text that an agent repeats.
        where = "" if inferred else f" Its reference is in `kept`; pass it to {SETTLE_CALL}."
        error.kept_diagnostics = {  # type: ignore[attr-defined]
            "kept_state": "applied" if inferred else "outcome_unknown", "attempts": keeping.attempts,
            **({} if inferred else {"read_first": read_first}),
        }
        if keeping.held:
            error.kept_diagnostics["kept_state"] = HELD  # type: ignore[attr-defined]
            error.kept_fate = f"{found} {_received(INPUT_RECEIVED_UNKNOWN, keeping)}{where}"  # type: ignore[attr-defined]
            return
        if keeping.not_kept is not None:
            # Past a cap the row records how the save ended, without its input (`Attempt.ending`).
            because = _because(keeping.not_kept)
            error.kept_fate = (  # type: ignore[attr-defined]
                f"{found} Your input was not kept, because {because}; Evermatter lists this save without it.{where}")
            error.kept_diagnostics["not_kept"] = keeping.not_kept  # type: ignore[attr-defined]
            return
        error.kept_fate = f"{found} {INPUT_HELD_UNKNOWN}{where}"  # type: ignore[attr-defined]
        return
    if keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = _retry(ref, fill, overrides)  # type: ignore[attr-defined]
        error.kept_fate = _received(INPUT_RECEIVED, keeping) if keeping.held else INPUT_KEPT  # type: ignore[attr-defined]
        if fill == NO_REDEEM:
            error.kept_fate += f" {NEW_EDIT_STEP}"  # type: ignore[attr-defined]
        elif fill is not None and fill not in (overrides or {}):
            error.kept_fate += f" {fill_sentence(fill)}"  # type: ignore[attr-defined]
        error.kept_diagnostics = {"kept_state": HELD if keeping.held else KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        return
    # An unconfirmed save may have landed, so a resend there waits for the agent's own read.
    resend = step if unknown else _RESEND
    if keeping.not_kept == "unavailable":
        error.kept = "unavailable"  # type: ignore[attr-defined]
        error.kept_fate = f"{_UNAVAILABLE} {resend}"  # type: ignore[attr-defined]
    else:
        error.kept = "not_kept"  # type: ignore[attr-defined]
        full = f" {_FULL_ON_PERSONAL}" if keeping.not_kept != "too_large" and _personal() else ""
        error.kept_fate = (  # type: ignore[attr-defined]
            f"Your input was not kept, because {_because(keeping.not_kept)}. {resend}{full}"
        )
    error.kept_diagnostics = {"not_kept": keeping.not_kept}  # type: ignore[attr-defined]


def _mark_busy(
    error: BaseException, keeping: Keeping, fill: str | None, overrides: Mapping[str, Any] | None = None,
) -> None:
    """Mark the busy answer (`save_answer.busy_answer`): the reply resends, so it names no redeem sentence.

    `agent_refusal.reply` leads it with the busy sentence, and puts what was kept in the diagnostics.
    """
    from . import write_intake

    if keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = _retry(ref, fill, overrides)  # type: ignore[attr-defined]
        error.kept_fate = (  # type: ignore[attr-defined]
            _received(_INPUT_RECEIVED_BUSY, keeping) if keeping.held else "Your input is kept.")
        error.kept_diagnostics = {"kept_state": HELD if keeping.held else KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
    elif keeping.not_kept == "unavailable":
        error.kept = "unavailable"  # type: ignore[attr-defined]
        error.kept_fate = "Your input was not kept."  # type: ignore[attr-defined]
        error.kept_diagnostics = {"not_kept": keeping.not_kept}  # type: ignore[attr-defined]
    else:
        error.kept = "not_kept"  # type: ignore[attr-defined]
        because = _because(keeping.not_kept)
        fate = f"Your input was not kept, because {because}."
        error.kept_fate = fate  # type: ignore[attr-defined]
        error.kept_diagnostics = {"not_kept": keeping.not_kept}  # type: ignore[attr-defined]
