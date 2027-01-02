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
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from . import context_refs

if TYPE_CHECKING:
    from .operation_entries import Custody
    from .upload_sessions import Session
    from .write_intake_pins import Pin, Pinning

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
#: The same wait for a refusal, whose input is lost on a miss. A busy answer that the answer budget ended keeps the short
#: one: it is quick by contract, and its sender sends the same save again.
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
    # The override a redeem leaves to fill with the current id (`Capture.fill`), so a
    # reply names it without reading the stored arguments.
    ("redeem_fill", "TEXT"),
    # The decision an agent prepared for the person to confirm (`write_intake_settle`).
    ("prepared_decision", "TEXT"),
    # When the row's grace ends for a link that it names and never staged (`drop_links`).
    ("links_until", "REAL"),
    # The digest of the row's own call, so that the same call sent again and landed closes the row:
    # `_failed_by_call` reads it on queued failures, and `keep` writes it on every kept row so the target
    # supersession can tell a resend of the row's own call from a different save of its target even after a
    # cap dropped the input (`_settle_resend`). Unstaged pins also keep the exact handle call here,
    # while `argument_digest` identifies that call by contents. A kept write adds the column to an older store.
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
    # The arguments that the refusal was about, as JSON: only these may hold another value in the save that closes the
    # row (`write_intake_refused`). Null on a row of an earlier release, which its refusal's code alone describes.
    ("refused_arguments", "TEXT"),
)
#: The outcome's mark of an open row whose target a later save wrote, on a row that recorded no version to compare.
WRITTEN_SINCE = "$.written_since"
#: The columns that a kept write may name and a store from an older release lacks; each kept write adds them.
_LATE_COLUMNS = ("resend_digest", "read_first", "read_first_at", "claim_read_at", "resend_claim", "refused_arguments")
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
    attach_again: tuple[str, ...] = ()
    placed: tuple[Pin, ...] = ()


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


def unwritten_failure_sql(row: str = "") -> str:
    """A failed queued save whose failure proves that nothing committed.

    A failure that may have committed (`unresolved_effect_sql`), a partly stored batch and a confirmed cleanup are not.
    """
    from .write_intake import FAILED, INCOMPLETE_SAVE
    from .write_intake_access import CONFIRMED_CLEANUP, unresolved_effect_sql

    prefix = f"{row}." if row else ""
    return (f"{prefix}state = '{FAILED}' AND NOT {unresolved_effect_sql(row)} "
            f"AND {prefix}error_code IS NOT '{INCOMPLETE_SAVE}' AND {prefix}error_code IS NOT '{CONFIRMED_CLEANUP}'")


def _answerable_failure_sql() -> str:
    """An unwritten failure (`unwritten_failure_sql`) with no custody. The others keep their own next step, whatever
    target they name."""
    return f"kept_custody = 0 AND {unwritten_failure_sql()}"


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


_HELD_CALL_INDEX = "intake_kept_held_call"
_HELD_CALL = "kept_custody = 1 AND superseded_at IS NULL AND resend_digest <> argument_digest"


#: The open tries that did not land, by the claim of their call. Its digest leads, which each key and each login of the
#: same call share (`answer_not_landed`).
_NOT_LANDED_INDEX = "intake_not_landed_call"


def _not_landed_sql() -> str:
    from .write_intake_settle import NOT_LANDED_CODE

    return (f"error_code = '{NOT_LANDED_CODE}' AND kept_custody = 1 AND superseded_at IS NULL "
            "AND resend_claim IS NOT NULL AND file_states IS NULL")


def _index_not_landed(conn: sqlite3.Connection) -> None:
    conn.execute(f"CREATE INDEX IF NOT EXISTS {_NOT_LANDED_INDEX} ON intake(resend_claim) WHERE {_not_landed_sql()}")


def _index_held_calls(conn: sqlite3.Connection) -> None:
    conn.execute(f"CREATE INDEX IF NOT EXISTS {_HELD_CALL_INDEX} ON intake(scope, command, resend_digest) "
                 f"WHERE {_HELD_CALL}")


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
        _index_held_calls(conn)
        _index_not_landed(conn)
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
    _index_held_calls(conn)
    _index_not_landed(conn)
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
    #: The arguments that the refusal was about (`write_intake_refused`); None where no error is at hand.
    refused: frozenset[str] | None = None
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
    #: The override its redeem leaves to fill with the current id of its page or row (`Capture.fill`).
    fill: str | None = None
    #: False for a row that records how a save ended and keeps no input: commit evidence proved it
    #: landed.
    keeps_input: bool = True
    #: A crash or outcome-unknown row: it records how its save ended even past a cap, without its
    #: input.
    ending: bool = False
    #: When the try began, where its row is written later: a save that landed in between answers it
    #: (`answer_not_landed`). None for a row that is written as its try ends.
    began: float | None = None
    #: The call that identifies the attempt, where the stored one names pinned files
    #: (`write_intake_pins.Pinning.identity`).
    identity: Mapping[str, Any] | None = None
    #: An exact resend can share the redeem claim while its original held handles are still live.
    held_call_digest: str | None = None
    #: The row's `file_states`, and the bytes of its pinned files, which the byte caps count.
    files: Sequence[Mapping[str, Any]] = ()
    pinned_bytes: int = 0
    #: Whether an outcome-unknown row is read-first (`read_first_of`); None for every other row.
    read_first: bool | None = None
    #: The end of the answer budget W on the monotonic clock, for a busy answer: the kept write may use what is left.
    answer_by: float | None = None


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
    `REFUSED_BOUND_SECONDS` instead: a late answer costs less than the input. The target key's read keeps the short
    one. A busy answer given before W ends adds the rest of W to both.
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
    unused = max(0.0, attempt.answer_by - started) if attempt.answer_by is not None else 0.0
    deadline = started + unused + wait
    if attempt.target is None:
        # Read before any cap can drop the input, so a row written without it still has its key.
        key_deadline = started + (unused + bound) * _KEY_SHARE
        target, guard, resolved_target = _written_key(vault_root, attempt, key_deadline)
        attempt = replace(attempt, target=target or (), guard=guard or attempt.guard, resolved_target=resolved_target)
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
            keeping = _keep(vault_root, attempt, encoded, size, max(deadline, time.monotonic() + wait), limits,
                            pinning=pinning)
        if oversized and keeping.intake_id is not None:
            return replace(keeping, not_kept="too_large")
        return keeping
    except Exception as error:  # noqa: BLE001 - keeping fails open: the refusal still answers
        log.warning("a refused save's input could not be kept: %s", type(error).__name__)
        _count_miss("unavailable")
        return Keeping(None, not_kept="unavailable")


def _refusal_awaited(attempt: Attempt) -> bool:
    """Whether a caller waits for this refusal on its own thread, and the refusal is no quick busy answer.

    Without an answer budget (`answer_by` is None) a busy answer comes after the whole wait for the store, and its sender may
    be gone before it sends again. An abandoned request (`told` is False) can be kept on the store's request thread, which must not wait here.
    """
    from . import save_answer

    return attempt.told and (attempt.answer_by is None or not save_answer.is_busy_code(attempt.error_code))


def keep_with_files(vault_root: Path, attempt: Attempt, *,
                    saved: Sequence[Mapping[str, Any]] = (),
                    sent: Mapping[str, Any] | None = None, borrow_holds: bool = True) -> Keeping:
    """`keep`, where the save's unstored staged files go with a new row as pinned files.

    The stored call names each by its pinned handle, and the row is found again by the files' bytes
    (`write_intake_pins.identity`). The save's exit releases every staged file as the command
    would have released it (`write_intake_pins.deferral`). `saved` names the files that a partly
    saved capture stored, which the row records and its redeem does not send again; `sent` is
    that capture's whole call, which identifies the row.
    """
    from . import write_intake, write_intake_pins

    declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
    # An applied row keeps no files: nothing would ever release them.
    keeps = attempt.keeps_input and attempt.state != write_intake.APPLIED
    holds = write_intake_pins.unstaged_holds(vault_root, attempt.arguments, declared) if keeps and borrow_holds else []
    identity = write_intake_pins.identity(sent if sent is not None else attempt.arguments, declared, unstaged=holds)
    files = [*write_intake_pins.waiting(), *holds] if keeps else []
    pinning = write_intake_pins.plan(attempt.arguments, files, declared) if files else None
    states = [{**receipt, "state": "stored"} for receipt in saved]
    arguments, missing = write_intake_pins.without_unpinned(
        pinning.arguments if pinning else attempt.arguments, declared, set())
    attempt = replace(attempt, arguments=arguments, identity=identity or attempt.arguments, files=[*states, *missing],
                      held_call_digest=digest(sent if sent is not None else attempt.arguments) if holds else None)
    if pinning is None:
        return keep(vault_root, attempt)
    with write_intake_pins.holding(pinning) as held:
        if not held:
            _count_miss("unavailable")
            return Keeping(None, not_kept="unavailable")
        keeping = keep(vault_root, attempt, pinning=pinning)
        if keeping.created and keeping.intake_id is not None:
            write_intake_pins.published(vault_root, keeping.intake_id, replace(pinning, pins=keeping.placed))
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
        if attempt.held_call_digest is not None:
            _index_held_calls(conn)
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
            "SELECT id, attempt_count, write_attempt, refused_arguments, file_states FROM intake INDEXED BY intake_kept_attempt "
            "WHERE scope = ? AND command = ? AND argument_digest = ? AND state = ? AND superseded_at IS NULL "
            "AND kept_custody = 1 LIMIT 1",
            (attempt.scope, attempt.command, argument_digest, attempt.state),
        ).fetchone()
        if existing is not None:
            missing = write_intake_pins.names_to_attach(write_intake_pins.states(existing["file_states"]))
            if (owner := arrival_session.get()) is not None and attempt.state == KEPT and not missing:
                owner.end_retries(write_intake.ref_for(existing["id"]))
            if attempt.write_attempt is not None and existing["write_attempt"] == attempt.write_attempt:
                return Keeping(existing["id"], attempts=existing["attempt_count"], attach_again=missing)
            # The row keeps the time of its latest try: an older one that is filed late must not put it before a save that
            # landed in between. A new attempt replaces the grace timestamp, including when no reply named it. An unknown attempt
            # records its own classification and claim, from its own outcome time.
            conn.execute(
                "UPDATE intake SET attempt_count = attempt_count + 1, error_code = ?, error = ?, updated_at = ?, "
                "told_at = ?, accepted_at = MAX(accepted_at, COALESCE(?, accepted_at)), write_attempt = ?, "
                "claim_key = COALESCE(?, claim_key), "
                "resend_claim = COALESCE(?, resend_claim), refused_arguments = ?, "
                "read_first = COALESCE(?, read_first), read_first_at = CASE WHEN ? THEN ? ELSE read_first_at END "
                "WHERE id = ?",
                (attempt.error_code, error, now, told_at, attempt.began, attempt.write_attempt, attempt.claim_key,
                 attempt.resend_claim, _refused_text(attempt, existing["refused_arguments"]),
                 _flag(attempt.read_first), attempt.read_first is True, now, existing["id"]),
            )
            return Keeping(existing["id"], attempts=existing["attempt_count"] + 1, attach_again=missing)
        scope_totals, cell_totals = _totals(conn, attempt.scope)
        kept_pins = ()
        if pinning is not None:
            # Staged files have their existing priority. An upload that exceeds the byte budget stays in its hold.
            remaining = min(limits.scope_bytes - scope_totals[1], limits.cell_bytes - cell_totals[1]) - size
            staged = tuple(pin for pin in pinning.pins if not pin.file.unstaged)
            remaining -= sum(pin.file.size for pin in staged)
            chosen = list(staged)
            for pin in pinning.pins:
                if pin.file.unstaged and pin.file.size <= remaining:
                    chosen.append(pin)
                    remaining -= pin.file.size
            kept_pins = tuple(chosen)
        pinned_bytes = sum(pin.file.size for pin in kept_pins) if pinning is not None else attempt.pinned_bytes
        full = _full(limits, scope_totals, cell_totals, size + pinned_bytes)
        if full is not None:
            _count_miss(full)
            if not attempt.ending:
                return Keeping(None, not_kept=full)
            # A crash or outcome-unknown row still records how its save ended: past a cap it is
            # written without its input, and the reply says so.
            encoded, argument_digest = None, None
        intake_id = uuid.uuid4().hex
        declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
        placed = ()
        if encoded is not None and kept_pins:
            if (owner := arrival_session.get()) is not None and attempt.state == KEPT:
                owner.end_retries(write_intake.ref_for(intake_id))
            placed = write_intake_pins.place(vault_root, intake_id, attempt.scope,
                                            replace(pinning, pins=kept_pins), deadline=deadline)
        if encoded is not None and pinning is not None:
            dropped = {write_intake_pins.SCHEME + pin.id for pin in pinning.pins if pin not in placed}
            arguments, missing = write_intake_pins.without_unpinned(attempt.arguments, declared, dropped)
            selected = replace(pinning, pins=placed)
            attempt = replace(attempt, arguments=arguments, pinned_bytes=selected.size,
                              files=[*attempt.files, *selected.states(), *missing])
            encoded = write_intake._json(arguments)  # noqa: SLF001 - use the same encoding after dropping handles
        pins = encoded is not None and bool(attempt.files)
        if attempt.held_call_digest is not None and any(pin.file.unstaged for pin in placed):
            resend_digest = attempt.held_call_digest
        names_link = encoded is not None and write_intake_pins.names_link(attempt.arguments, declared)
        collection, item = (tuple(attempt.target) + (None, None))[:2]
        write_intake._add_declaration_marker(conn)  # noqa: SLF001 - one seek; an upgraded store lacks the column
        seq = conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
            "next_attempt_at, error_code, error, finished_at, argument_form, argument_digest, attempt_count, "
            "scope, target_collection, target_item, claim_key, told_at, kept_custody, write_attempt, outcome, "
            # A kept row never replays, so it cannot change a declaration before a later save does.
            "redeem_fill, declaration_change, file_states, pinned_bytes, links_until, "
            "resolved_guard, resolved_target, resend_digest, read_first, read_first_at, resend_claim, "
            "refused_arguments) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 1, ?, ?, ?, 0, "
            "?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                intake_id, attempt.command, encoded, write_intake._json(dict(attempt.principal)),  # noqa: SLF001
                write_intake._json(dict(attempt.surface)) if attempt.surface else None,  # noqa: SLF001
                attempt.state, now if attempt.began is None else attempt.began, now, now, attempt.error_code, error,
                now if attempt.state in (write_intake.FAILED, write_intake.APPLIED) else None,
                attempt.form, argument_digest, attempt.scope,
                _key_text(collection), _key_text(item), attempt.claim_key, told_at, attempt.write_attempt,
                write_intake._json(dict(attempt.outcome)) if attempt.outcome else None,  # noqa: SLF001
                attempt.fill,
                write_intake._json(list(attempt.files)) if pins else None,  # noqa: SLF001
                attempt.pinned_bytes if pins else 0,
                now + GRACE_SECONDS if names_link else None,
                write_intake._json(dict(attempt.guard)) if attempt.guard else None,  # noqa: SLF001
                write_intake._json(attempt.resolved_target) if attempt.resolved_target else None,  # noqa: SLF001
                resend_digest, _flag(attempt.read_first), now if attempt.read_first else None,
                attempt.resend_claim, _refused_text(attempt),
            ),
        ).lastrowid
        if attempt.title:
            write_intake._add_titles(conn)  # noqa: SLF001
            conn.execute("INSERT INTO intake_titles (seq, title) VALUES (?, ?)", (seq, attempt.title))
        missing_names = write_intake_pins.names_to_attach(attempt.files) if pins else ()
        return Keeping(intake_id, attempts=1, not_kept=full, created=encoded is not None,
                       attach_again=missing_names, placed=placed)


def _refused_text(attempt: Attempt, earlier: str | None = None) -> str | None:
    """What the refusals of this call were about: a busy vault can refuse it again and name nothing."""
    if attempt.refused is None:
        return earlier
    return json.dumps(sorted(attempt.refused.union(json.loads(earlier or "[]"))))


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


_WIRE_CALL: ContextVar[tuple[str, str, dict[str, Any]] | None] = ContextVar("exomem_kept_wire_call", default=None)
arrival_session: ContextVar[Session | None] = ContextVar("arrival_session", default=None)


@contextmanager
def wire_call(tool: str, command: str, arguments: Mapping[str, Any]) -> Iterator[None]:
    """Mark this request's call as spelled by a typed tool: its kept row stores the tool's own arguments."""
    reset = _WIRE_CALL.set((tool, command, dict(arguments)))
    try:
        yield
    finally:
        _WIRE_CALL.reset(reset)


def spelled_call() -> tuple[str, dict[str, Any]] | None:
    """The typed tool that spelled this request's call, with the arguments that its caller sent, or None."""
    wire = _WIRE_CALL.get()
    return None if wire is None else (wire[0], wire[2])


@contextmanager
def wire_call_with(command: Any, values: Mapping[str, Any]) -> Iterator[None]:
    """Carry new `values` of the grouped command's arguments in this request's typed call, if one spelled it."""
    from .public_surface import typed_tool

    wire = _WIRE_CALL.get()
    if not values or wire is None or wire[1] != command.name:
        yield
        return
    tool, name, arguments = wire
    typed = typed_tool(tool)
    with wire_call(tool, name, {**arguments, **{typed.wire_field(leaf): value for leaf, value in values.items()}}):
        yield


#: Stands where the agent writes the row's current id: an edit kept by a key alone stated no version to redeem on.
ROW_ID_SLOT = "<the row's current id>"
#: The argument of edit_note that names its page. A new body for a page that the call named by its title leaves it to
#: fill, because only the page's id says which version the agent read.
PAGE_FILL = "note"
PAGE_ID_SLOT = "<the page's current id>"
#: Stands where the agent writes the place that a refused edit should have named (`place_slots`).
PLACE_SLOT = "<the corrected place>"


#: The step of a kept save that needs a change, for an app whose list has no tool that changes the kept call.
MAKE_AGAIN = "Make this save again with its own tool, with the correction. This app cannot change the kept copy."


def redeem_call(ref: str, fill: str | None = None, overrides: Mapping[str, Any] | None = None) -> dict[str, Any] | str:
    """The redeem that sends a kept save again; a refused redeem's own `overrides` stay in it, as its row keeps none.

    An app without the doors sends a kept save only as it was made, so one that needs a change gets `MAKE_AGAIN`.
    """
    from . import capabilities

    if not capabilities.has_doors():
        if fill is not None or overrides:
            return MAKE_AGAIN
        return capabilities.active_call_route("triage_memory", {"action": "redeem-save", "ref": ref})
    arguments: dict[str, Any] = {"ref": ref}
    sent = dict(overrides or {})
    if fill is not None:
        sent.setdefault(fill, PAGE_ID_SLOT if fill == PAGE_FILL else ROW_ID_SLOT)
    if sent:
        arguments["overrides"] = sent
    return {"tool": REDEEM_TOOL, "arguments": {"operation": REDEEM_OPERATION, "arguments": arguments}}


def redeem_name() -> str:
    """What a block of many kept saves writes for each redeem that its one `redeem_call` shows."""
    from . import capabilities

    if capabilities.has_doors():
        return REDEEM_OPERATION
    return capabilities.active_spell_call("triage_memory", {"action": "redeem-save", "ref": ""})[0]


#: The key, in a refused redeem's stored refusal and in each later reply that offers the row's redeem, that says the
#: refused redeem sent overrides. The row keeps only this mark: a stored copy of the overrides would outlive the
#: save's dropped input and the grace end of any link they name.
OVERRIDES_NOT_KEPT = "overrides_not_kept"


def _retry(ref: str, fill: str | None, overrides: Mapping[str, Any] | None) -> dict[str, Any]:
    from .governance import scrubber

    retry = redeem_call(ref, fill, overrides)
    cleaned, hit = scrubber.scrub_value(retry)
    if hit:
        # A redaction placeholder can become stored data if an agent resends it.
        return {"ref": ref, OVERRIDES_NOT_KEPT: True,
                "next_step": "Send the overrides again without credentials. The last retry included protected text."}
    return {"ref": ref, "redeem": cleaned}


def overrides_not_kept_sql(table: str) -> str:
    """SQL for the mark of the row's stored refusal (`OVERRIDES_NOT_KEPT`): 1, or NULL."""
    return f"CASE WHEN json_valid({table}.error) THEN json_extract({table}.error, '$.{OVERRIDES_NOT_KEPT}') END"


def overrides_not_kept(marked: Any) -> dict[str, Any]:
    """What a reply that offers a kept row's redeem adds when its last refused redeem sent overrides."""
    from . import capabilities

    if not marked:
        return {}
    if not capabilities.has_doors():
        return {OVERRIDES_NOT_KEPT: True, "next_step": MAKE_AGAIN}
    return {OVERRIDES_NOT_KEPT: True,
            "next_step": "Its last redeem was refused, and the overrides that redeem sent are not kept. "
                         "Send them again in this redeem's `overrides`."}


def fill_sentence(fill: str) -> str:
    """Where the agent finds the current id for the override that a redeem leaves to fill."""
    from . import capabilities

    if not capabilities.has_doors():
        what = "page" if fill == PAGE_FILL else "row"
        return f"Read the {what} first, then make this edit again on the id that the read gives."
    if fill == PAGE_FILL:
        return f"Before you redeem it, read the page and set `{fill}` to the id that the read gives."
    return (f"Before you redeem it, set `{fill}` to the row's current id: the add or edit "
            "reply gives it, and so does a query of the collection.")


def place_slots(arguments: Mapping[str, Any], tool: str | None, refused: Collection[str],
                missing: Collection[str] = ()) -> dict[str, Any]:
    """The overrides that a redeem leaves to fill where the kept call `arguments` was refused for the place it names,
    or for a place among the `missing` arguments of its tool.

    A later edit with a corrected place is another edit for `write_intake_carried`, so only this redeem closes the row.
    Each slot stands under the name that the stored call uses, in its `operation` where the call has one.
    """
    from .public_surface import typed_tool
    from .write_intake_carried import PLACES

    typed = typed_tool(tool)
    routes = typed.routes if typed is not None else ()

    def spelled(places: Collection[str]) -> set[str]:
        return {name for leaf in places for name in (
            leaf, *(names[leaf] for route in routes for names in (route.inverse, route.spelled) if leaf in names))}

    lacking = spelled(PLACES).intersection(missing)
    names = spelled(PLACES.intersection(refused)) | lacking
    if not names:
        return {}
    edits = arguments.get("edits")
    top = arguments if isinstance(edits, list) else (*arguments, *sorted(lacking))
    slots: dict[str, Any] = {name: PLACE_SLOT for name in top if name in names}
    if isinstance(operation := arguments.get("operation"), Mapping):
        slots |= {"operation": within} if (within := place_slots(operation, tool, refused)) else {}
    if isinstance(edits, list) and (lacking or any(
            isinstance(edit, Mapping) and names.intersection(edit) for edit in edits)):
        slots["edits"] = f"<all the edits, with {PLACE_SLOT[1:-1]}>"  # an override replaces a list whole
    return slots


def _place_sentence(slots: Mapping[str, Any]) -> str:
    """The next step of an edit that was refused for its place, before what became of its input."""
    from . import capabilities

    names = ", ".join(f"`{name}`" for name in _slot_names(slots))
    if not capabilities.has_doors():
        return f"Make the edit again with the right {names}."
    return (f"To correct {names}, fill it into the redeem in `kept` and send that, not a new edit: "
            "a new edit with another place leaves this save listed.")


def _slot_names(slots: Mapping[str, Any]) -> list[str]:
    return [name for key, value in slots.items() for name in (_slot_names(value) if isinstance(value, Mapping) else (key,))]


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


def commit_answer(error: BaseException) -> bool | None:
    """What a refusal proves about its save, read the same way by a redeem, the drainer and a receipt's settlement.

    `True`: the save committed and only its reply was lost (`writer_lease._PostCommitOutcomeUncertain` carries
    `committed: true` at the top; a committed cleanup failure carries it in its outcome, and is not this). `False`:
    a coded refusal that proves nothing was written, raised as an `OpError` or as a "CODE: reason" error. `None`:
    a fault, an unknown outcome, a committed failure, or a commit that may have left parts unapplied (it carries
    `unapplied`, even as null when no result said which).
    """
    from . import cli_ops

    refusal = cli_ops.public_refusal(error) if isinstance(error, Exception) else None
    if refusal is None or refusal.get("code") == OUTCOME_UNKNOWN:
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

    The refusal returned is `error`, except for a partly saved capture that the dispatch reported
    as an uncertain outcome (`_partial`): the capture's own refusal names each file it stored.

    The seam's one writer for a synchronous exit. It keeps nothing inside an intake replay (the replay's own row is
    the entry), for a caller whose authority the intake may not replay (a delegated session has no stored
    principal, so no scope), for a fault without a code, for a refusal that wrote a held candidate, and for a save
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
    #: The argument a redeem leaves for the agent to fill with the current id, when an edit named its page or row by a
    #: key alone. The row keeps it, so every later reply that names the row names the slot too.
    fill: str | None = None
    #: The claim of the same call sent again (`Attempt.resend_claim`). A stored claim does not repeat it: `encode`.
    resend_claim: str | None = None
    #: The guards that the server wrote for the call (`WireTool.complete`), which the stored arguments do not hold.
    guard: dict[str, Any] | None = None

    def encode(self) -> str | None:
        """The claim's text, or None when the arguments are over the intake's bound (that input is not kept)."""
        from . import write_intake

        text = write_intake._json({  # noqa: SLF001
            "command": self.command, "arguments": self.arguments, "form": self.form, "tool": self.tool,
            "principal": self.principal, "surface": self.surface, "scope": self.scope,
            "title": self.title, "attempt": self.attempt,
            "fill": self.fill, **({"guard": self.guard} if self.guard else {}),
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
            fill=data.get("fill"), guard=data.get("guard"),
        )

    def leaf(self) -> dict[str, Any] | None:
        """The grouped command's fields of the stored call, to read its target.

        None where the stored call's route is unclear.
        """
        return _leaf_of(self.command, self.arguments, self.form, self.tool)

    def attempted(self, refusal: Mapping[str, Any], *, told: bool = True, claim_key: str | None = None,
                  state: str = KEPT, outcome: Mapping[str, Any] | None = None,
                  error: BaseException | None = None) -> Attempt:
        """The attempt that `refusal` ended. `error` is the one it was read from, which says what it was about."""
        from . import write_intake_refused

        return Attempt(
            command=self.command, arguments=self.arguments, form=self.form, principal=self.principal,
            surface={**(self.surface or {}), **({"tool": self.tool} if self.tool else {})} or None,
            scope=self.scope, error_code=str(refusal.get("code") or "OP_ERROR"),
            error={key: refusal[key] for key in ("code", "message", "remediation") if refusal.get(key) is not None},
            claim_key=claim_key, resend_claim=self.resend_claim, told=told, title=self.title,
            write_attempt=self.attempt, state=state, outcome=outcome, fill=self.fill, guard=self.guard,
            refused=None if error is None else write_intake_refused.arguments(error, self.tool),
        )


def _read_only(vault_root: Any) -> bool:
    from . import serving_vault

    return serving_vault.read_only(vault_root)


def _leaf_of(
    command: str, arguments: Mapping[str, Any], form: ArgumentForm, tool: str | None
) -> dict[str, Any] | None:
    """The grouped command's fields of a stored call; None where its route is unclear."""
    if form == "leaf":
        return dict(arguments)
    from .public_surface import typed_tool

    surface = typed_tool(tool)
    if surface is None:
        return None
    if surface.reads is not None:
        reached, leaf = surface.refused_call(arguments) or (None, None)
        return leaf if reached == command else None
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
                      or write_intake_target.first_row_key(custody, leaf)
                      or write_intake_target.named_row_key(custody, leaf))
            resolved = guard = None
            if custody.binding is not None:
                # A read that only asks to be tried again is asked once more: a row kept without the version of its
                # page can never be redeemed.
                for last in (False, True):
                    try:
                        resolved, guard = write_intake_guard.bound_recorded(
                            vault_root, custody, leaf, dead_claim=attempt.claim_key is not None,
                        )
                        break
                    except request_budget.ReadBudgetExhausted:
                        raise
                    except Exception as error:  # noqa: BLE001 - a statement that the page does not hold still names its page
                        log.debug("a kept row's exact target could not be read", exc_info=True)
                        if last or not write_intake_target.soon(error):
                            break
            if custody.names_a_page and resolved is None:
                # The save can land under another name of its page (`_settle_resend`).
                page = write_intake_bound_target.named_page(Path(vault_root), leaf.get("path"))
                resolved = None if page is None else page.key
                if page is not None and custody.binding == "observation":
                    guard = write_intake_guard.page_recorded(
                        vault_root, leaf, page, dead_claim=attempt.claim_key is not None)
            if custody.binding is not None or custody.names_a_page:
                return target, guard, resolved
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
    from . import held_uploads, serving_vault, write_intake, write_intake_access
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
    custody = save_custody(command, leaf)
    if custody is None:
        return None
    try:
        form, stored, tool = _stored_call(command, leaf)
    except ValueError:
        # An edit the surface cannot read is no save to keep: the leaf refuses it with its own error.
        return None
    if isinstance(leaf.get("upload"), Mapping) and not any(
            (leaf.get(name) or stored.get(name)) for name in ("content", "text", "files", *held_uploads.UPLOAD_EXCLUDED_FIELDS)):
        # A save's `upload={path}` only issues a send ticket and the save runs when the file arrives, so a refused
        # call has no input to redeem. One that also holds a text or files is refused for both, and they are kept.
        # imports.file's `upload` is a token string and stays a covered input.
        return None
    return Capture(
        command=command.name, arguments=stored, form=form, tool=tool, principal=dict(principal),
        surface=_surface_record(), scope=write_intake_access.recorded_scope(principal),
        title=write_intake._stored_title(leaf, command), attempt=uuid.uuid4().hex,  # noqa: SLF001
        fill=_fill_field(command, leaf, custody, form, tool), guard=_server_guard(custody, leaf, form, tool),
    )


def _server_guard(custody: Any, leaf: Mapping[str, Any], form: ArgumentForm, tool: str | None) -> dict[str, Any] | None:
    """The guards of a call whose tool lets the server write them, so that a redeem never lands on a later version."""
    from . import write_intake_guard
    from .public_surface import typed_tool

    typed = typed_tool(tool) if form == "wire" else None
    return write_intake_guard._stated(custody, leaf) if typed is not None and typed.complete is not None else None  # noqa: SLF001


def _surface_record() -> dict[str, Any] | None:
    """The surface that took the call. A refusal of the arguments comes before one is bound, so it states the tool list."""
    from . import capabilities, write_intake

    bound = write_intake.surface_record()
    if bound is None and not capabilities.has_doors():
        return {"tool_list": capabilities.current_tool_list()}
    return bound


def redeem_held_resend(vault_root: Path, command: Any, leaf: Mapping[str, Any]) -> Any:
    """Make an exact resend and a redeem contend for the same kept row."""
    from . import held_uploads, write_intake, write_intake_pins, write_intake_redeem
    from .cli_ops import OpError

    if arrival_session.get() is not None or not leaf.get("files"):
        return None
    declared = write_intake_pins.parameters(command.name, "leaf", None)
    references = [item.get("download_url") for item in write_intake_pins.files_sent(leaf, declared)
                  if isinstance(item, Mapping) and held_uploads.is_held_reference(item.get("download_url"))]
    if not references or (captured := capture(vault_root, command, leaf)) is None:
        return None
    try:
        with write_intake._bounded_receipt_snapshot(vault_root) as conn:  # noqa: SLF001 - point read on the exact call
            if not _has_index(conn, _HELD_CALL_INDEX):
                return None
            row = conn.execute(
                f"SELECT id, state, file_states FROM intake INDEXED BY {_HELD_CALL_INDEX} "
                f"WHERE scope = ? AND command = ? AND resend_digest = ? AND {_HELD_CALL} "
                "AND state IN (?, ?, ?) ORDER BY seq DESC LIMIT 1",
                (captured.scope, captured.command, digest(captured.arguments), KEPT, REDEEMING, write_intake.APPLIED),
            ).fetchone()
        if row is None or write_intake_pins.names_to_attach(write_intake_pins.states(row["file_states"])):
            return None
        partial = bool(write_intake_pins.saved_before(row["file_states"]))
        # A save that landed or is running has spent the holds, so its row alone answers the same call. A kept one
        # runs only for a caller that still owns its session's holds, even if the person could redeem the row.
        if row["state"] == KEPT:
            owns = [held_uploads.pin_source(vault_root, reference, strict=True) is not None for reference in references]
            if not (all(owns) or partial and any(owns)):
                return None
    except FileNotFoundError:
        return None
    except write_intake._ScopedRetryUnavailable as error:  # noqa: SLF001 - same snapshot above
        raise _hold_unreadable() from error
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError, ValueError, AttributeError, KeyError, TypeError) as error:
        raise _hold_unreadable() from error
    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    original_files = {name: captured.arguments[name] for name in declared.handles if name in captured.arguments}
    # Use the original held handles on a resend, so the ordinary save also consumes its session's copy.
    try:
        return write_intake_redeem.redeem(vault_root, write_intake.ref_for(row["id"]),
                                         None if partial or row["state"] == write_intake.APPLIED else original_files)
    except OpError as error:
        # A concurrent redeem already has the kept input, even while the row is marked as running.
        error.nothing_to_keep = True
        raise


def _fill_field(command: Any, leaf: Mapping[str, Any], custody: Any, form: ArgumentForm, tool: str | None) -> str | None:
    """The redeem override that names the row or the page, left to fill when an edit stated no version of it.

    A row's stored call spells it in the tool's own words (`WireTool` routes carry the leaf-to-wire names).
    """
    from .edit_operations import OPERATION_MODELS
    from .public_surface import typed_tool

    wire_tool = typed_tool(tool) if form == "wire" else None
    if custody.names_row_by_key_alone(leaf):
        return "item_id" if wire_tool is None else wire_tool.wire_field("item_id")
    operation = leaf.get("operation")
    if wire_tool is None or not isinstance(operation, Mapping) or operation.get("expected_hash") is not None:
        return None
    version = getattr(OPERATION_MODELS.get(operation.get("kind")), "model_fields", {}).get("expected_hash")
    return PAGE_FILL if version is not None and version.is_required() else None


def _keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: BaseException,
               resend: Callable[[], str | None] | None = None) -> Exception | None:
    """Keep one exit's input. A refusal that is no certain, uncommitted one of the owner's own keeps nothing:
    a fault without a code, a committed or unknown outcome, a login the service could not verify
    (an authority refusal), a refusal that wrote a held candidate, a busy answer whose leaf wrote nothing. Returns the refusal to answer
    with in place of `error`, if any."""
    from . import cli_ops, write_intake, write_intake_refused

    if getattr(error, "kept", None) is not None or not isinstance(error, Exception):
        return None
    if getattr(error, "nothing_to_keep", False) is True:
        return None
    refusal = cli_ops.public_refusal(error)
    if refusal is not None and refusal.get("code") == OUTCOME_UNKNOWN:
        if arrival_session.get() is None:
            _settle_unknown(vault_root, command, leaf, error, refusal)
        return None
    if (partial := _partial(error)) is not None:
        return _keep_partial(vault_root, command, leaf, partial)
    if refusal is None or _committed(refusal) is not False or write_intake.refuses_login(error):
        return None
    # A redeemable row could race the session's retry.
    if arrival_session.get() is not None:
        from . import upload_sessions

        if upload_sessions.retries_itself(str(refusal.get("code"))):
            return None
    held = refusal.get("held")
    if isinstance(held, Mapping) and held.get("held_id"):
        return
    captured = capture(vault_root, command, leaf)
    if captured is not None:
        captured = replace(captured, resend_claim=_resend_claim(resend))
        attempt = replace(captured.attempted(refusal, error=error), answer_by=getattr(error, "answer_by", None))
        kept = keep_with_files(Path(vault_root), attempt)
        mark(error, kept, fill=captured.fill, places=place_slots(
            captured.arguments, captured.tool, attempt.refused, write_intake_refused.missing(error)))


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
    attempt = replace(captured.attempted(cli_ops.public_refusal(error) or {}, error=error), arguments=rest)
    kept = keep_with_files(Path(vault_root), attempt, saved=[dict(file.receipt) for file in stored],
                           sent=captured.arguments)
    mark(error, kept, fill=captured.fill, partly=(len(stored), total))
    return error


def _settle_unknown(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: Exception,
                    refusal: Mapping[str, Any]) -> None:
    """`MUTATION_OUTCOME_UNKNOWN` at the seam: the target check, else a `failed` row marked outcome unknown.

    A match is inferred applied and keeps the arguments, since it does not prove this attempt wrote them. Either way
    the reply leads with "Not confirmed:", and no redeem runs for it: the save may already have landed.
    """
    from . import write_intake, write_intake_target
    from .commands import save_custody

    captured = capture(vault_root, command, leaf)
    custody = save_custody(command, leaf) if captured is not None else None
    if captured is None or custody is None:
        return  # a call that the intake cannot keep keeps its fail-closed claim and its text
    read_first = read_first_of(command, leaf)
    inferred = write_intake_target.check(vault_root, custody, leaf) == "match"
    attempt = captured.attempted(
        refusal, state=write_intake.APPLIED if inferred else write_intake.FAILED,
        outcome={"inferred": True} if inferred else {"outcome_unknown": True},
        # The call's claim names the row, so the call's next identical call finds it (`claim_hold`).
        claim_key=getattr(error, "claim_key", None),
    )
    attempt = replace(attempt, ending=True, read_first=None if inferred else read_first)
    keeping = keep_with_files(Path(vault_root), attempt)
    # "" names the save's target: an untitled save is read there (`write_intake_settle.named`).
    mark(error, keeping, unconfirmed=captured.title or "", inferred=inferred, read_first=read_first)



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


def answer_not_landed(vault_root: Path, claim: str, landed_at: float, idempotency: Any) -> int:
    """A save landed under ``claim``: close the tries of the same call that did not; returns how many rows it closed.

    The invariant: a try that did not land is listed only as long as no later save of the same call (registration,
    command and arguments) has landed, whichever of the sweep and the landing comes first. "Later" means landed after
    the try began, so an equal save that was meant as a second one stays listed when it fails.

    The sweep writes the row of a dead try some time after it (`write_intake_sweep`), so the landing can come before
    the row. It therefore marks the open claims of the call first and closes their rows after that, and the sweep
    writes its row first and reads the mark after that (`close_answered`): at least one of the two sees the other.
    The same call is the claim's digest, so a key, a login and a turn of the queue make no difference. A row with files
    is left to `_settle_resend`, which knows them by their bytes. Raises where a store cannot be read.
    """
    from . import write_intake, write_intake_access
    from .governance import principal as principal_module

    who = principal_module.current_principal()
    record = write_intake.principal_record(who)
    if record is None or not write_intake_access.scopes(record):
        return 0
    scope, call = write_intake_access.recorded_scope(record), claim.partition(":")[0]
    registration = write_intake_access.registration_range(scope)
    if registration is not None and not write_intake._stored_details_admitted(vault_root, who, record=False):  # noqa: SLF001
        registration = None  # another login's failure is the caller's to clear only where the caller may read it
    low, high = registration or (scope, scope + "\0")
    idempotency.mark_landed(str(vault_root.resolve(strict=False)), call, (low, high), landed_at)
    where = (f"{_not_landed_sql()} AND state IN ('{KEPT}', '{write_intake.FAILED}') "
             "AND resend_claim >= ? AND resend_claim < ? AND scope >= ? AND scope < ? AND accepted_at <= ?")
    return _close_replaced(vault_root, where, (f"{call}:", f"{call};", low, high, landed_at))


def close_answered(vault_root: Path, claim_key: str, idempotency: Any) -> None:
    """Close the row that the sweep just wrote for the dead claim, where a save of the same call landed before it
    (`answer_not_landed`). Raises where a store cannot be read or written, so that the claim stays for the next pass."""
    landed_at = idempotency.marked_landed(claim_key)
    if landed_at is not None:
        _close_replaced(vault_root, f"{_not_landed_sql()} AND claim_key = ? AND accepted_at <= ?", (claim_key, landed_at))


def _close_replaced(vault_root: Path, where: str, values: tuple[Any, ...]) -> int:
    """Close the open rows of `where`, whose own call landed in another try, as replaced ones. Their input stays."""
    from . import write_intake

    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            if not _indexes_not_landed(conn):
                return 0  # the store is from an earlier release, which named no claim on such a row
            if conn.execute(f"SELECT 1 FROM intake WHERE {where} LIMIT 1", values).fetchone() is None:
                return 0
    except FileNotFoundError:
        return 0  # no store: nothing was ever kept here
    now = time.time()
    with write_intake._write(vault_root, deadline=deadline) as conn:  # noqa: SLF001
        return conn.execute(
            "UPDATE intake SET superseded_at = ?, state = ?, updated_at = ?, "
            "outcome = json_set(COALESCE(outcome, '{}'), '$.settled_by_resend', json('true')) "
            f"WHERE {where}", (now, KEPT, now, *values)).rowcount


def _indexes_not_landed(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                        (_NOT_LANDED_INDEX,)).fetchone() is not None


def settle_resend(vault_root: Any, command: Any, leaf: Mapping[str, Any],
                  result: Mapping[str, Any] | None = None, *, already_stored: int | None = None,
                  landed_at: float | None = None, receipt: str | None = None, claim: str | None = None) -> str | None:
    """A covered save committed: settle the open kept rows it answers (decision 15).

    The open `kept` row of the same call, scope and command closes as applied, and its arguments go,
    since the save it would redeem has landed. A queued failure of the same call closes the same way, whichever login
    of the registration sent it, when the caller may read stored details. Another `kept` or `not_landed` row of the
    same scope and target is superseded when this save holds each of its values (`_stands_for`). It keeps its arguments
    and stays redeemable, and leaves the agent's open saves. A queued save of the same scope and target that failed
    with nothing committed is marked `later_save_at`: it stays failed and listed, and its entry names the later save.
    Each lookup is an indexed seek, and only a hit takes the write. A miss leaves the row open for the owner.

    An unknown save of the same call closes the same way, and an unknown save of any scope whose target this save
    wrote becomes read-first. Returns the title for the second-copy sentence ("" names the target) when a closed
    unknown save added content (OpenSpec settle-unknown-save-outcomes, decisions 3 and 6), else None.

    `already_stored`: the save wrote nothing, because the vault held that many files of it already. When these are all
    its files, it settles the rows of the same call and the rows whose files are among them, and no other.

    `landed_at` is when the save landed, or `receipt` names the queued save that knows it. A row that was refused
    later is about another save, so it stays. An unknown outcome of the same call is answered whenever it was kept:
    the landing itself can have lost its reply.

    `claim` is the one that the save landed under: the tries of the same call that did not land are closed by it
    (`answer_not_landed`).
    """
    context: dict[str, Any] = {}
    # A receipt whose save has no time here was settled in its own turn of the queue, which knows when it landed.
    if claim is not None and (landed_at is not None or receipt is None) and not _read_only(vault_root):
        from . import writer_lease

        try:
            at = landed_at if landed_at is not None else time.time()
            answer_not_landed(Path(vault_root), claim, at, writer_lease.get_manager().idempotency)
        except Exception:  # noqa: BLE001 - settling never changes the save that committed
            log.warning("the earlier tries of a landed save could not be closed", exc_info=True)
    try:
        return _settle_resend(Path(vault_root), command, leaf, result, context, already_stored, landed_at, receipt)
    except Exception:  # noqa: BLE001 - settling never changes the save that committed
        command_name = getattr(command, "name", str(command))
        intake_ids = ",".join(context.get("intake_ids", ())) or "unknown"
        log.warning("a resent save's kept row could not be settled: command %s, intake %s",
                    command_name, intake_ids, exc_info=True)
        return None


def _failed_by_call(conn: sqlite3.Connection, leaf: Mapping[str, Any], command: str, scope: str,
                    registration: tuple[str, str] | None, landed_at: float) -> list[tuple[str, str, bool]]:
    """The queued failures of the registration whose own call is `leaf`, as (id, scope of the login that sent it,
    whether its effect is unknown). One that was refused after `landed_at` is about another save.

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
            f"AND state = '{write_intake.FAILED}' AND kept_custody = 0 AND superseded_at IS NULL "
            f"AND (updated_at <= ? OR {write_intake_access.unresolved_effect_sql()})) "
            "WHERE scope >= ? AND scope < ? LIMIT ?",
            (digest(leaf), command, landed_at, low, high, _SUPERSEDE_LIMIT),
        )
    ]


def _replaced(conn: sqlite3.Connection, vault_root: Path, index: str, same_target: str, values: tuple[Any, ...],
              own_call: tuple[str, str], leaf: Mapping[str, Any], wrote: bool) -> tuple[list[str], list[str]]:
    """The ids of the open kept rows of its target that the landed save `leaf` replaces, and of those that it saves.

    A row of the same call is replaced. Any other row is replaced by `_stands_for`. A row that holds files is saved
    then: its files and all its other values landed in a new upload, so it has nothing left to send. A save that wrote
    nothing, because the vault held its files already, stands only for such a row.
    """
    from . import write_intake_pins

    # The read before the write also opens a store that no kept write has given the late columns yet.
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    late = ", ".join(name if name in present else f"NULL AS {name}" for name in ("resend_digest", "refused_arguments"))
    replaced, saved = [], []
    for row in conn.execute(
        f"SELECT id, command, argument_digest, {late}, argument_form, surface, file_states, error_code "
        f"FROM intake INDEXED BY {index} WHERE {same_target}", values,
    ).fetchall():
        if row["command"] != own_call[0]:
            continue  # another command saves something else, also from the same arguments
        if own_call[1] in (row["argument_digest"], row["resend_digest"]):
            replaced.append(row["id"])
            continue
        holds_files = bool(write_intake_pins.pinned_ids(row["file_states"]))
        if (wrote or holds_files) and _stands_for(conn, vault_root, row, leaf):
            (saved if holds_files else replaced).append(row["id"])
    return replaced, saved


def _stands_for(conn: sqlite3.Connection, vault_root: Path, row: sqlite3.Row, leaf: Mapping[str, Any]) -> bool:
    """Whether a landed save of the row's command and target leaves the row nothing to save.

    One rule decides for every command, tool and file route: the landed save holds everything that the row would have
    saved (`write_intake_carried.carries`). A row with files holds the only copy of their bytes, so the landed save
    must have stored the same bytes too. A row whose input was not kept says nothing that could be compared, so only
    its own call closes it (`_replaced`).
    """
    from . import commands, write_intake_carried, write_intake_pins, write_intake_refused
    from .command_surface import resolve_command
    from .public_surface import typed_tool

    files = write_intake_pins.kept_contents(vault_root, row["file_states"])
    stored = conn.execute("SELECT arguments FROM intake WHERE id = ?", (row["id"],)).fetchone()["arguments"]
    if files is None or stored is None:
        return False
    tool = (json.loads(row["surface"]) if row["surface"] else {}).get("tool") if row["argument_form"] == "wire" else None
    arguments = json.loads(stored)
    kept_leaf = _leaf_of(row["command"], arguments, row["argument_form"] or "leaf", tool)
    command = resolve_command(row["command"], commands.product_commands_for("mcp"))
    kept_custody = None if command is None or kept_leaf is None else commands.save_custody(command, kept_leaf)
    if kept_custody is None:
        return False
    if (typed := typed_tool(tool)) is not None:
        # The landed call holds the tool's own translation, which spells the links and the reviewed decision another way.
        reached, translated = _translated(typed, arguments)
        kept_leaf = translated if translated is not None and reached == row["command"] else kept_leaf
        beside = _left_out(typed, arguments, kept_leaf)
        if beside.keys() & kept_leaf.keys():
            return False  # it gave one name two values, and no save holds both
        kept_leaf = {**kept_leaf, **beside}
    if files:
        landed = write_intake_pins.stored_contents()
        if not write_intake_pins.all_bytes(files) <= write_intake_pins.all_bytes(landed):
            return False
        declared = write_intake_pins.parameters(row["command"], "leaf", None)
        kept_leaf = write_intake_pins.by_contents(kept_leaf, files, declared)
        leaf = write_intake_pins.with_no_more_files(
            write_intake_pins.by_contents(leaf, landed, declared), kept_leaf, declared)
    refused = (write_intake_refused.of_code(row["error_code"]) if row["refused_arguments"] is None
               else frozenset(json.loads(row["refused_arguments"])))
    # A call that ran names every argument, so a default says nothing that the refused call did not.
    kept_leaf, leaf = (commands._arguments_with_defaults(command.leaf, values)  # noqa: SLF001 - the signature's own defaults
                       for values in (kept_leaf, leaf))
    return write_intake_carried.carries(kept_custody, leaf, kept_leaf, refused)


def _left_out(surface: Any, arguments: Mapping[str, Any], leaf: Mapping[str, Any]) -> dict[str, Any]:
    """The values of a kept typed call that its grouped call `leaf` lost: fields that its action does not take, names
    that the tool does not have, and names in its bag that a field of the tool or the server sets."""
    left = {name: value for name, value in arguments.items() if name not in surface.model.model_fields}
    if surface.reads is not None:
        reading = surface.reads(arguments)
        return {**left, **(reading[2] if reading is not None else {})}
    route = surface.selected_route(arguments)
    bag = arguments.get(route.bag) if route is not None and route.bag else None
    unread = {**(bag if isinstance(bag, Mapping) else {}), **left}
    return {name: value for name, value in unread.items() if name not in leaf or leaf[name] != value}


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
    leaves its row open. So does a landing whose lost answer could have named omitted input.
    """
    from . import write_intake
    from .mutation_terminal import whole_landing

    where = f"{_LANDABLE} AND superseded_at IS NULL"
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            if not _names_resend_claims(conn):
                return 0
            claims = {row["id"]: row["resend_claim"] for row in conn.execute(
                f"SELECT id, resend_claim FROM intake INDEXED BY intake_kept_grace WHERE {where}")}
            # Also the tries that did not land (`answer_not_landed`).
            if _indexes_not_landed(conn):
                claims |= {row["id"]: row["resend_claim"] for row in conn.execute(
                    f"SELECT id, resend_claim FROM intake INDEXED BY {_NOT_LANDED_INDEX} "
                    f"WHERE {_not_landed_sql()} AND state = '{write_intake.FAILED}'")}
    except FileNotFoundError:
        return 0  # no store: nothing was ever kept here
    landed = idempotency.landed(list(claims.values())) if claims else {}
    closing = [(intake_id, *landed[claim]) for intake_id, claim in claims.items() if claim in landed]
    if not closing:
        return 0
    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    closed, answered = 0, []
    with write_intake._write(vault_root, deadline=deadline) as conn:  # noqa: SLF001
        for intake_id, landed_at, answer in closing:
            sent, custody = landing_requirements(conn, intake_id)
            if whole_landing(custody, answer, committed=True, files=sent, full_reply=True):
                closed += _close_as_landed(conn, intake_id, f"{where} AND updated_at <= ?", (landed_at,)) is not None
                answered.append((intake_id, landed_at))
    return closed + sum(_close_replaced(
        vault_root, f"{_not_landed_sql()} AND state = '{write_intake.FAILED}' AND id = ? AND accepted_at <= ?", each)
        for each in answered)


def resent(conn: sqlite3.Connection, intake_id: str, idempotency: Any) -> str | None:
    """How the row's own call stands where it was sent again, in the write transaction of a redeem that would send it.

    "applied" once it landed whole since the row's last refusal, and then this closes the row, as `settle_landed`
    does. "open" while it may still run. "partial", "owed" or "unknown" where it may have written since that refusal
    (`IdempotencyStore.dead_redeem_claim`). None where nothing speaks against the redeem, which also finds the files
    of a landing whose lost answer could have named a text of one as left out. Raises where the claim
    cannot be read, so a redeem sends nothing on a guess. For a row that a later save replaced, the time of that
    save stands in for the refusal's: no column keeps the refusal's own.
    """
    from .mutation_terminal import whole_landing

    if _waits_in_queue(conn, intake_id):
        return "open"
    row = conn.execute(f"SELECT resend_claim, updated_at FROM intake WHERE id = ? AND {_LANDABLE}",
                       (intake_id,)).fetchone() if _names_resend_claims(conn) else None
    standing = None if row is None else idempotency.standings([row["resend_claim"]]).get(row["resend_claim"])
    if standing is None:
        return None
    stands, since, answer = standing
    if stands == "uncommitted" or (stands != "open" and since < row["updated_at"]):
        return None
    if stands == "applied":
        sent, custody = landing_requirements(conn, intake_id)
        if not whole_landing(custody, answer, committed=True, files=sent, full_reply=True):
            # A file redeem can check an earlier copy. An incomplete page or batch must be checked before sending.
            return None if custody is not None and custody.finds_copies else "partial"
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
    if row["claim"] is None:
        return False
    # `origin` holds the key of the call, and the queue files an edit under the JSON that came. So the same save under
    # a key of its own, and an edit, are found only by their payload.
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


def save_requirements(command: Any, leaf: Mapping[str, Any] | None) -> tuple[Custody | None, int]:
    """The operation declaration and the number of files its answer must account for."""
    from . import write_intake_pins
    from .commands import save_custody

    if command is None or leaf is None:
        return None, 0
    declared = write_intake_pins.parameters(command.name, "leaf", None)
    return save_custody(command, leaf), len(write_intake_pins.files_sent(leaf, declared))


def landing_requirements(conn: sqlite3.Connection, intake_id: str) -> tuple[int, Custody | None]:
    """Read the kept call's declared custody and count the files it must account for."""
    from . import commands
    from .command_surface import resolve_command

    row = conn.execute("SELECT command, arguments, argument_form, surface FROM intake WHERE id = ?",
                       (intake_id,)).fetchone()
    if row is None or row["arguments"] is None:
        return 0, None
    command = resolve_command(row["command"], commands.PRODUCT_COMMANDS)
    leaf = _leaf_of(row["command"], json.loads(row["arguments"]), row["argument_form"] or "leaf",
                    (json.loads(row["surface"]) if row["surface"] else {}).get("tool"))
    custody, sent = save_requirements(command, leaf)
    return sent, custody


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


def _finished_at(vault_root: Path, receipt: str, deadline: float) -> float:
    """When the queued save that `receipt` names landed; 0.0 where nothing says it, so no row counts as older."""
    from . import write_intake

    with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
        row = conn.execute("SELECT finished_at FROM intake WHERE id = ?", (receipt.removeprefix(write_intake.REF_PREFIX),)).fetchone()
    return row["finished_at"] or 0.0 if row is not None else 0.0


def _settle_resend(vault_root: Path, command: Any, leaf: Mapping[str, Any],
                   result: Mapping[str, Any] | None, context: dict[str, Any] | None = None,
                   already_stored: int | None = None, landed_at: float | None = None,
                   receipt: str | None = None) -> str | None:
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
    deadline = time.monotonic() + WRITE_BOUND_SECONDS
    if landed_at is None:
        landed_at = _finished_at(vault_root, receipt, deadline) if receipt is not None else time.time()
    # The open kept rows of the same call: a definite refusal, or a save whose outcome is unknown (decision 6).
    where = ("scope = ? AND command = ? AND argument_digest = ? AND state IN (?, ?) AND superseded_at IS NULL "
             f"AND kept_custody = 1 AND (state = '{KEPT}' AND updated_at <= ? OR error_code IS '{OUTCOME_UNKNOWN}')")
    values = (captured.scope, captured.command, argument_digest, KEPT, write_intake.FAILED, landed_at)
    custody = save_custody(command, leaf)
    target = None if custody is None else write_intake_target.key(vault_root, custody, leaf, result, for_resend=True)
    open_target = ("state IN (?, ?) AND scope = ? AND superseded_at IS NULL AND kept_custody = 1 "
                   f"AND {_resendable_target_sql()} = 1 AND updated_at <= ?")
    open_values = (KEPT, write_intake.FAILED, captured.scope, landed_at)
    own_call = (captured.command, argument_digest)
    keys = [target] if custody is None else [target, write_intake_target.first_row_key(custody, leaf),
                                             write_intake_target.named_row_key(custody, leaf)]
    # The lookups of the open kept rows with this save's target: each its index, its condition and its values.
    lookups = [("intake_kept_target", f"target_collection = ? AND target_item = ? AND {open_target}",
                (*found_key, *open_values))
               for found_key in keys if found_key is not None and found_key[1] is not None]
    if custody is not None and custody.names_a_page and isinstance((page := (result or {}).get("path")), str):
        # A page answers to its title, its path and an id of each of its versions, so a save that names one or a
        # statement of one is found by the page's path too.
        lookups.append(("intake_kept_attempt",
                        "json_extract(resolved_target, '$[0]') = ? AND command = ? AND argument_digest IS NOT NULL "
                        f"AND {open_target}", (page, captured.command, *open_values)))
    answered = (f"target_collection = ? AND target_item = ? AND scope = ? AND later_save_at IS NULL "
                f"AND updated_at <= ? AND {_answerable_failure_sql()}")
    answered_values = (*(target or ("", "")), captured.scope, landed_at)
    # The unknown saves of every scope whose target this save wrote: each becomes read-first from now (decision 3).
    # The seeks lead with the target columns, so leaving the scope out keeps them seeks.
    unresolved = write_intake_access.unresolved_effect_sql()
    kept_unknown = ("target_collection = ? AND target_item = ? AND state = 'failed' AND superseded_at IS NULL "
                    f"AND kept_custody = 1 AND {unresolved}")
    queued_unknown = f"target_collection = ? AND target_item = ? AND state = 'failed' AND kept_custody = 0 AND {unresolved}"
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
                replaced, whole = _replaced(conn, vault_root, *lookup, own_call, leaf, wrote)
                saved += whole
                if replaced:
                    replacing.append((*lookup, replaced))
            # A row that stays and recorded no version is told that its target changed, so its redeem overwrites nothing.
            closing = {*saved, *(row["id"] for row in found), *(row for *_lookup, ids in replacing for row in ids)}
            outdated = [] if not wrote or custody is None or custody.profile is None else sorted({
                row[0] for index, same_target, found_values in lookups for row in conn.execute(
                    f"SELECT id FROM intake INDEXED BY {index} WHERE {same_target} AND command = ? "
                    f"AND state = '{KEPT}' AND resolved_guard IS NULL AND json_extract(outcome, '{WRITTEN_SINCE}') IS NULL",
                    (*found_values, captured.command))} - closing)
            # A local owner has no registration: only its own scope.
            failed = _failed_by_call(conn, leaf, captured.command, captured.scope,
                                     write_intake_access.registration_range(captured.scope), landed_at)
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
    if not any((found, saved, replacing, outdated, failed, answering, marking)):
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
        conn.executemany(
            f"UPDATE intake SET outcome = json_set(COALESCE(outcome, '{{}}'), '{WRITTEN_SINCE}', json('true')) "
            f"WHERE id = ? AND superseded_at IS NULL AND state = '{KEPT}'", [(row,) for row in outdated])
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
    from . import write_intake, write_intake_access, write_intake_pins, write_intake_unknown

    root = Path(vault_root)
    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    call_digest = digest(write_intake_pins.identity(captured.arguments, declared) or captured.arguments)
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
            registration = write_intake_access.registration_range(captured.scope)
            low, high = registration if registration is not None else (captured.scope, captured.scope + "\0")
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


def _hold_unreadable() -> Exception:
    from .cli_ops import OpError

    error = OpError("MUTATION_BUSY", "the earlier attempt of this save could not be checked",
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


def keep_abandoned(vault_root: Any, captured: Capture, error: BaseException, *, claim_key: str | None = None) -> None:
    """Keep the input of a request whose caller left on `MUTATION_ACKNOWLEDGEMENT_PENDING` and then saw it refused.

    No reply carried the row's reference, so it counts at once (no grace). Never raises.
    """
    from . import cli_ops, write_intake

    try:
        refusal = cli_ops.public_refusal(error) if isinstance(error, Exception) else None
        if refusal is None or _committed(refusal) is not False or write_intake.refuses_login(error):
            return
        held = refusal.get("held")
        if isinstance(held, Mapping) and held.get("held_id"):
            return
        keep_with_files(
            Path(vault_root), captured.attempted(refusal, told=False, claim_key=claim_key, error=error)
        )
    except Exception:  # noqa: BLE001 - keeping never changes what the request ends with
        log.warning("an abandoned request's input could not be kept", exc_info=True)


def titled(leaf: Mapping[str, Any]) -> str | None:
    """The title the sender gave, never the note or collection a save targets (`Capture.title` falls back to it)."""
    title = leaf.get("title")
    return title if isinstance(title, str) and title.strip() else None


def mark(error: BaseException, keeping: Keeping, *, unconfirmed: str | None = None, inferred: bool = False,
         fill: str | None = None, partly: tuple[int, int] | None = None, queued: bool = False,
         read_first: bool = False, overrides: Mapping[str, Any] | None = None,
         places: Mapping[str, Any] | None = None) -> None:
    """Attach what was kept to the refusal, for every surface's reply (`cli_ops.public_refusal`).

    No fate sentence names the kept reference: `kept` carries it, so an agent does not repeat it to the person.

    `unconfirmed` titles the save whose outcome nobody knows ("" names its target). Its reply leads "Not confirmed:",
    gives the step that `read_first` picks (`write_intake_settle.unknown_step`), and gives no redeem: the save may
    already have landed. Its remediation is that step, so the reply never says that every identical retry fails. A
    save that no row holds gets the step without its settlement. `fill` names the redeem override
    that the agent fills with the current id (`Capture.fill`). `partly` counts the stored
    files of a partly saved capture, of all its files: its reply leads "Partly saved:". `queued` marks a save that is
    accepted and has not run: its reply says it is queued and not saved yet, with the queued state. `overrides` are those
    of the refused redeem that this reply offers again (`redeem_call`). `places` are the slots of a save that was refused
    for the place it names (`place_slots`): its reply leads the fate with the redeem that corrects them.
    """
    from . import capabilities, write_intake

    if keeping.attach_again:
        ref = write_intake.ref_for(keeping.intake_id)
        names = ", ".join(keeping.attach_again)
        error.kept = {"ref": ref}  # type: ignore[attr-defined]
        error.kept_fate = (  # type: ignore[attr-defined]
            f"Send these files again before redeeming the kept save: {names}." if capabilities.has_doors()
            else f"Make the save again and attach these files again: {names}.")
        error.kept_diagnostics = {"attach_again": list(keeping.attach_again)}  # type: ignore[attr-defined]
        if partly is not None:
            error.kept_lead = f"Partly saved: {partly[0]} of {partly[1]} files are saved."  # type: ignore[attr-defined]
            error.kept_diagnostics.update(files_saved=partly[0], files=partly[1])  # type: ignore[attr-defined]
        if unconfirmed is not None:
            from .write_intake_settle import unknown_step

            error.kept_lead = _NOT_CONFIRMED_LEAD  # type: ignore[attr-defined]
            error.kept_diagnostics.update(  # type: ignore[attr-defined]
                kept_state="outcome_unknown", attempts=keeping.attempts, read_first=read_first)
            error.kept_fate = unknown_step(unconfirmed, read_first=read_first, kept=True)  # type: ignore[attr-defined]
            error.remediation = error.kept_fate  # type: ignore[attr-defined]
        return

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
        from .write_intake_redeem import merge

        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = _retry(ref, fill, merge(overrides or {}, places or {}))  # type: ignore[attr-defined]
        error.kept_fate = f"{_place_sentence(places)} {INPUT_KEPT}" if places else INPUT_KEPT  # type: ignore[attr-defined]
        if fill is not None and fill not in (overrides or {}):
            error.kept_fate += f" {fill_sentence(fill)}"  # type: ignore[attr-defined]
        elif not places and not capabilities.has_doors():
            error.kept_fate += " To correct it, make the save again with its own tool."  # type: ignore[attr-defined]
        error.kept_diagnostics = {"kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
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
        error.kept_fate = "Your input is kept."  # type: ignore[attr-defined]
        error.kept_diagnostics = {"kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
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
