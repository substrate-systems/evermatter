"""Kept saves: the input of a refused covered save, held in the intake until it is applied or dismissed.

A covered save (`operation_entries.Custody`) that the service refuses after authorization keeps its
arguments as one `kept` row in the intake store, so the content never lives only in the agent's
context. Identical refusals from one caller scope share a row (scope, command, argument digest).
Rows that keep content carry the kept-custody mark: they count in the kept caps, per scope and per
cell, and charge nothing to the queue's admission totals (`write_intake_capacity`).

The kept write has its own bound, so a slow store costs a refused save at most that long: on a miss
the reply says `kept: unavailable` and the miss is counted.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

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
#: The target key's read takes at most this share of the kept write's bound, so a slow collection
#: read leaves the row without its key and never delays the busy answer.
_KEY_SHARE = 0.5
#: The schema version of the kept indexes and totals. An older store is upgraded and recounted.
FORMULA_VERSION = 6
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
    # The override a redeem leaves to fill with the row's current id (`Capture.fill`), so a
    # reply names it without reading the stored arguments.
    ("redeem_fill", "TEXT"),
    # The decision an agent prepared for the person to confirm (`write_intake_settle`).
    ("prepared_decision", "TEXT"),
    # When the row's grace ends for a link that it names and never staged (`drop_links`).
    ("links_until", "REAL"),
    # Whether a later save to the row's target key stands in for the row (`operation_entries.Custody.answerable`). A
    # store that predates it adds both columns with the first row that records one (`_add_answer_columns`), so no
    # recount of the kept rows is needed.
    ("answerable", "INTEGER"),
    # The digest of a queued failure's own call, so that the same call sent again and landed closes the row
    # (`_supersedable`). It is not `argument_digest`, which marks a row that holds its input for a redeem.
    ("resend_digest", "TEXT"),
)
#: The index of the claim an open receipt names, on the column that only such a receipt adds.
REPLAY_KEY_INDEX = ("CREATE INDEX IF NOT EXISTS intake_replay_key ON intake(replay_key) "
                    "WHERE replay_key IS NOT NULL")


def has_answer_columns(conn: sqlite3.Connection) -> bool:
    return any(row[1] == "answerable" for row in conn.execute("PRAGMA table_info(intake)"))


def _add_answer_columns(conn: sqlite3.Connection) -> None:
    """Add the clearing columns to a store that lacks them, in the caller's write transaction."""
    if not has_answer_columns(conn):
        for name in ("answerable", "resend_digest"):
            conn.execute(f"ALTER TABLE intake ADD COLUMN {name} {dict(_COLUMNS)[name]}")


def answerable_sql(conn: sqlite3.Connection, row: str = "", *, later: bool = True) -> str:
    """Whether a save to the row's target key may clear the row, as a SQL condition on the row's side.

    A later save clears a row only when both stand in for each other (`Custody.answerable`): `later` says whether the
    later save does. A row written before its answerability was recorded is cleared by any later save, as it was then,
    so its notice does not change under it.
    """
    if not has_answer_columns(conn):
        return "1"
    column = f"{row}.answerable" if row else "answerable"
    return f"({column} IS NOT 0)" if later else f"({column} IS NULL)"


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
            scope_rows=read("EXOMEM_KEPT_WRITE_MAX_ROWS", 64),
            scope_bytes=read("EXOMEM_KEPT_WRITE_MAX_BYTES", 64 * mib),
            cell_rows=read("EXOMEM_KEPT_WRITE_CELL_MAX_ROWS", 256),
            cell_bytes=read("EXOMEM_KEPT_WRITE_CELL_MAX_BYTES", 256 * mib),
        )


@dataclass(frozen=True, slots=True)
class Keeping:
    """The outcome of one kept write: the row's id, or why nothing was kept."""

    intake_id: str | None
    attempts: int = 0
    not_kept: NotKept | None = None
    #: A new row that holds the attempt's input: it takes the attempt's staged files.
    created: bool = False


#: Each input not kept, by its `NotKept` cause, and the time of the last one (`/metrics.json`).
MISSES_METRIC = "exomem_kept_write_misses_total"
LAST_MISS_METRIC = "exomem_kept_write_last_miss_unixtime"


def _count_miss(cause: str) -> None:
    from . import metrics

    metrics.inc_counter(MISSES_METRIC, {"cause": cause})
    metrics.set_gauge(LAST_MISS_METRIC, int(time.time()))
    if cause == "unavailable":
        log.warning("a refused save's input could not be kept within its bound")
    else:
        log.warning("a refused save's input was not kept: %s", cause)


def digest(arguments: Any) -> str:
    """The digest that identical refusals share: the stored arguments' canonical JSON."""
    text = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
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


def _resendable_target_sql() -> str:
    from .write_intake import FAILED
    from .write_intake_settle import NOT_LANDED_CODE

    # Unknown failures stay open for the owner. Index the distinction for a target seek.
    return f"(state = '{KEPT}' OR (state = '{FAILED}' AND error_code = '{NOT_LANDED_CODE}'))"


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
    conn.execute("CREATE INDEX IF NOT EXISTS intake_claim_key ON intake(claim_key) WHERE claim_key IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_links ON intake(links_until) "
                 "WHERE links_until IS NOT NULL")
    # The dead-claim sweep's skips (`claims_named`): a redeem's own claim, and an open receipt's
    # claim where the store has receipts that name one (`write_intake._add_replay_key` indexes a
    # column it adds later).
    conn.execute("CREATE INDEX IF NOT EXISTS intake_redeem_key ON intake(redeem_key) "
                 "WHERE redeem_key IS NOT NULL")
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
    #: Whether a later save to the target key stands in for this one (`Custody.answerable`), read with its target.
    answerable: bool | None = None
    claim_key: str | None = None
    #: A reply names the row: it waits out the grace before the notice counts it.
    told: bool = True
    state: str = KEPT
    title: str | None = None
    #: The call that wrote it. A second write by the same call (the claim site and the completion hook can both reach
    #: one abandoned request) changes nothing.
    write_attempt: str | None = None
    #: What an `applied` or `failed` row records of how it ended (`outcome`): inferred applied, or outcome unknown.
    outcome: Mapping[str, Any] | None = None
    #: The override its redeem leaves to fill with the row's current id (`Capture.fill`).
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


def keep(vault_root: Path, attempt: Attempt, *, bound: float | None = None,
         limits: Limits | None = None, pinning: Pinning | None = None) -> Keeping:
    """Write one exit's row: a new `kept` row, or one more attempt on an identical open row.

    `bound` defaults to `WRITE_BOUND_SECONDS`, read when `keep` runs.
    Never raises for a store fault: a miss within `bound` is `unavailable` and is counted.
    """
    from . import write_intake

    # One bound covers the whole kept write: the target key's read takes at most its share, and the
    # upsert has what is left.
    started = time.monotonic()
    if bound is None:
        bound = WRITE_BOUND_SECONDS
    deadline = started + bound
    if attempt.target is None:
        # Read before any cap can drop the input, so a row written without it still has its key.
        key_deadline = started + bound * _KEY_SHARE
        target, guard, resolved_target, answerable = _written_key(vault_root, attempt, key_deadline)
        attempt = replace(attempt, target=target or (), guard=guard, resolved_target=resolved_target,
                          answerable=answerable)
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
        keeping = _keep(vault_root, attempt, encoded, size, deadline, limits, pinning=pinning)
        if oversized and keeping.intake_id is not None:
            return replace(keeping, not_kept="too_large")
        return keeping
    except Exception:  # noqa: BLE001 - keeping fails open: the refusal still answers
        log.debug("a refused save's input could not be kept", exc_info=True)
        _count_miss("unavailable")
        return Keeping(None, not_kept="unavailable")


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
    states = [{"state": "stored", **receipt} for receipt in saved]
    if pinning is None:
        return keep(vault_root, replace(attempt, identity=identity, files=states))
    with write_intake_pins.holding(pinning) as held:
        if not held:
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
    from . import cloud_cell, write_intake

    if cloud_cell.cloud_read_only_enabled() or not write_intake.store_path(vault_root).exists():
        return
    try:
        deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
        store = write_intake._write  # noqa: SLF001
        with store(vault_root, deadline=deadline, work_deadline=deadline) as conn:
            ensure_schema(conn)
    except Exception:  # noqa: BLE001 - a later keep can prepare the store within its bound
        log.warning("the intake store could not take the kept schema at start", exc_info=True)


@contextmanager
def _transaction(vault_root: Path, deadline: float, *, prepare: bool = False) -> Iterator[sqlite3.Connection]:
    """Use one deadline for opening, preparing and writing the kept store."""
    from . import write_intake, write_intake_access, write_intake_capacity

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
            # An empty store needs its scope index before the first retained row makes it non-empty.
            if conn.execute("SELECT 1 FROM intake LIMIT 1").fetchone() is None and not write_intake_access.indexed(conn):
                write_intake_access.ensure_index(conn)
        yield conn
        if time.monotonic() >= deadline:
            raise TimeoutError


def _keep(vault_root: Path, attempt: Attempt, encoded: str | None, size: int, deadline: float,
          limits: Limits, *, pinning: Pinning | None) -> Keeping:
    from . import write_intake, write_intake_pins

    with _transaction(vault_root, deadline, prepare=True) as conn:
        now = time.time()
        if attempt.claim_key is not None:
            # A claim has one row: a sweep cut short after its write resumes here and writes no
            # second one.
            swept = conn.execute("SELECT id, attempt_count FROM intake INDEXED BY intake_claim_key "
                                 "WHERE claim_key = ? LIMIT 1", (attempt.claim_key,)).fetchone()
            if swept is not None:
                return Keeping(swept["id"], attempts=swept["attempt_count"])
        identity = attempt.identity if attempt.identity is not None else attempt.arguments
        argument_digest = digest(identity) if encoded is not None else None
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
            # A new attempt replaces the grace timestamp, including when no reply named it.
            conn.execute(
                "UPDATE intake SET attempt_count = attempt_count + 1, error_code = ?, error = ?, updated_at = ?, "
                "told_at = ?, write_attempt = ? WHERE id = ?",
                (attempt.error_code, error, now, told_at, attempt.write_attempt, existing["id"]),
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
        pins = encoded is not None and bool(attempt.files)
        if pins and pinning is not None:
            write_intake_pins.place(vault_root, intake_id, attempt.scope, pinning, deadline=deadline)
        declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
        names_link = encoded is not None and write_intake_pins.names_link(attempt.arguments, declared)
        collection, item = (tuple(attempt.target) + (None, None))[:2]
        write_intake._add_declaration_marker(conn)  # noqa: SLF001 - one seek; an upgraded store lacks the column
        _add_answer_columns(conn)
        seq = conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
            "next_attempt_at, error_code, error, finished_at, argument_form, argument_digest, attempt_count, "
            "scope, target_collection, target_item, claim_key, told_at, kept_custody, write_attempt, outcome, "
            # A kept row never replays, so it cannot change a declaration before a later save does.
            "redeem_fill, declaration_change, file_states, pinned_bytes, links_until, "
            "resolved_guard, resolved_target, answerable) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 1, ?, ?, ?, 0, "
            "?, ?, ?, ?, ?, ?)",
            (
                intake_id, attempt.command, encoded, write_intake._json(dict(attempt.principal)),  # noqa: SLF001
                write_intake._json(dict(attempt.surface)) if attempt.surface else None,  # noqa: SLF001
                attempt.state, now, now, now, attempt.error_code, error,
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
                attempt.answerable,
            ),
        ).lastrowid
        if attempt.title:
            write_intake._add_titles(conn)  # noqa: SLF001
            conn.execute("INSERT INTO intake_titles (seq, title) VALUES (?, ?)", (seq, attempt.title))
        return Keeping(intake_id, attempts=1, not_kept=full, created=encoded is not None)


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


def redeem_call(ref: str, fill: str | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"ref": ref}
    if fill is not None:
        arguments["overrides"] = {fill: ROW_ID_SLOT}
    return {"tool": REDEEM_TOOL, "arguments": {"operation": REDEEM_OPERATION, "arguments": arguments}}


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


def _personal() -> bool:
    from . import cloud_cell

    return not cloud_cell.cloud_mode_enabled()


def person_parts_on() -> bool:
    """Whether the parts that the person's own review backs run here: the owner's notice, the
    snapshot checks before a save runs, and preparing, settling and dismissing. Always on a personal
    install. A Cloud cell holds them until its gateway can confirm the person's decision; kept rows,
    redeem and supersede run there anyway."""
    return _personal()


def cloud_unknown_help(*, listed: bool, title: str = "the save") -> str:
    """The one landing check an agent can make while Cloud decisions are unavailable."""
    help_text = f"Check once whether {title} landed and tell the person what you found."
    if listed:
        return f"{help_text} Nothing more is needed from you. It stays listed as not confirmed."
    return f"{help_text} Nothing more is needed from you."


def keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any],
              error: BaseException) -> BaseException:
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
    """
    try:
        return _keep_exit(vault_root, command, leaf, error) or error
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

    def attempted(self, refusal: Mapping[str, Any], *, told: bool = True, claim_key: str | None = None,
                  state: str = KEPT, outcome: Mapping[str, Any] | None = None) -> Attempt:
        return Attempt(
            command=self.command, arguments=self.arguments, form=self.form, principal=self.principal,
            surface={**(self.surface or {}), **({"tool": self.tool} if self.tool else {})} or None,
            scope=self.scope, error_code=str(refusal.get("code") or "OP_ERROR"),
            error={key: refusal[key] for key in ("code", "message", "remediation") if refusal.get(key) is not None},
            claim_key=claim_key, told=told, title=self.title, write_attempt=self.attempt,
            state=state, outcome=outcome, fill=self.fill,
        )


def _leaf_of(
    command: str, arguments: Mapping[str, Any], form: ArgumentForm, tool: str | None
) -> dict[str, Any] | None:
    """The grouped command's fields of a stored call; None where its route is unclear."""
    if form == "leaf":
        return dict(arguments)
    from .public_tools import TOOLS

    surface = TOOLS.get(tool or "")
    route = None if surface is None else surface.selected_route(arguments)
    if route is None or route.command != command:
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


def _written_key(vault_root: Path, attempt: Attempt,
                 deadline: float) -> tuple[
                     tuple[str, str | None] | None, dict[str, Any] | None, tuple[str, str] | None, bool | None
                 ]:
    """The resend key, recorded guard, separate canonical target and answerability, read as the row's login.

    Read here, not when the call starts, so a save that commits pays no collection read for them.
    The reads stop at `deadline`, as a bounded store read stops (`request_budget.ReadCheckpoint`).
    A guard read can fail after the key is known. The redeem still has the key for its own read.
    """
    from . import (
        commands,
        request_budget,
        write_intake,
        write_intake_guard,
        write_intake_relation,
        write_intake_target,
    )
    from .command_surface import resolve_command
    from .governance.principal import request_scope

    budget = request_budget.RequestBudget(seconds=max(0.0, deadline - time.monotonic()))
    check = request_budget.ReadCheckpoint(budget, bound_store_reads=True)
    target = answerable = None
    try:
        tool = (attempt.surface or {}).get("tool")
        leaf = _leaf_of(attempt.command, attempt.arguments, attempt.form, tool)
        command = resolve_command(attempt.command, commands.product_commands_for("mcp"))
        custody = None if leaf is None or command is None else commands.save_custody(command, leaf)
        if custody is None:
            return None, None, None, None
        answerable = custody.answerable
        with request_scope(write_intake.restore_principal(attempt.principal)), \
                request_budget.checking(check):
            if custody.binding == "relation_review":
                proof = write_intake_relation.recorded(vault_root, leaf, dead_claim=attempt.claim_key is not None)
                return write_intake_target.key(vault_root, custody, leaf, proof), proof, None, answerable
            target = write_intake_target.key(vault_root, custody, leaf, for_resend=True)
            if custody.binding is not None:
                resolved, guard = write_intake_guard.bound_recorded(
                    vault_root, custody, leaf, dead_claim=attempt.claim_key is not None,
                )
                return target, guard, resolved, answerable
            resolved = None
            if custody.profile is not None and custody.values is None:
                if target is None or target[1] is None:
                    return target, None, None, answerable
                resolved = target[0], target[1]
            return target, write_intake_guard.recorded(vault_root, custody, leaf), resolved, answerable
    except request_budget.ReadBudgetExhausted:
        log.debug("a kept row's target was not read within its share of the kept write's bound")
    except Exception:  # noqa: BLE001 - a read failure still keeps the input
        log.debug("a kept row's target or guard could not be read", exc_info=True)
    return target, None, None, answerable


def capture(vault_root: Any, command: Any, leaf: Mapping[str, Any]) -> Capture | None:
    """The input of a covered save that the intake may keep, or None where it keeps nothing.

    None for a call inside an intake replay or a redeem (its own row is the entry), a caller whose
    authority the intake may not replay (a delegated session has no stored principal, so no scope),
    a read-only Cloud cell, and a call that is no covered save.
    """
    from . import cloud_cell, write_intake, write_intake_access
    from .commands import save_custody
    from .governance import principal as principal_module
    from .governance.egress import is_vault_root

    if write_intake._REPLAY.get() is not None or cloud_cell.cloud_read_only_enabled():  # noqa: SLF001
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
    return Capture(
        command=command.name, arguments=stored, form=form, tool=tool, principal=dict(principal),
        surface=write_intake.surface_record(), scope=write_intake_access.recorded_scope(principal),
        title=write_intake._stored_title(leaf, command), attempt=uuid.uuid4().hex,  # noqa: SLF001
        fill=_fill_field(command, leaf, custody, form, tool),
    )


def _fill_field(command: Any, leaf: Mapping[str, Any], custody: Any, form: ArgumentForm, tool: str | None) -> str | None:
    """The redeem override that names the row, left to fill when an edit stated no version of it.

    A row's stored call spells it in the tool's own words (`WireTool` routes carry the leaf-to-wire names).
    """
    if not custody.names_row_by_key_alone(leaf):
        return None
    if form == "wire":
        from .public_tools import TOOLS

        wire_tool = TOOLS.get(tool or "")
        route = next((r for r in wire_tool.routes if r.command == command.name
                      and all(leaf.get(key) == value for key, value in r.when.items())), None) if wire_tool else None
        if route is not None:
            return route.inverse.get("item_id", "item_id")
    return "item_id"


def _keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any],
               error: BaseException) -> Exception | None:
    """Keep one exit's input. A refusal that is no certain, uncommitted one of the owner's own keeps nothing:
    a fault without a code, a committed or unknown outcome, a login the service could not verify
    (an authority refusal), a refusal that wrote a held candidate. Returns the refusal to answer
    with in place of `error`, if any."""
    from . import cli_ops, write_intake

    if getattr(error, "kept", None) is not None or not isinstance(error, Exception):
        return None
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
        kept = keep_with_files(Path(vault_root), captured.attempted(refusal))
        mark(error, kept, fill=captured.fill)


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
        return
    inferred = write_intake_target.check(vault_root, custody, leaf) == "match"
    attempt = captured.attempted(
        refusal, state=write_intake.APPLIED if inferred else write_intake.FAILED,
        outcome={"inferred": True} if inferred else {"outcome_unknown": True},
    )
    keeping = keep_with_files(Path(vault_root), replace(attempt, ending=True))
    # The check names what the caller titled, not the page or collection the save targets: that target exists, so
    # "check whether it is there" would send the agent to look at the wrong thing (`Capture.title` falls back to it).
    mark(error, keeping, unconfirmed=_title(leaf) or "the change", inferred=inferred)


#: The index of the resend keys that queued saves that failed with no effect record, so a later save to the same
#: target finds them. It is created with the first key written, so a store with no such row never carries it.
_FAILED_TARGET_INDEX = "intake_failed_target"
#: The rows of one target that a later save may supersede in one pass; the kept caps bound the kept rows already.
_SUPERSEDE_LIMIT = 64


def record_failed_target(vault_root: Path, command_name: str, arguments: Mapping[str, Any],
                         principal: Mapping[str, Any], intake_id: str) -> None:
    """Record the resend key, the digest of the call and whether a later save answers it, of a queued save that ended
    failed with no effect.

    The same call sent again and applied clears the row from the notice. So does a later applied save to the same
    key, whatever its arguments, when both saves stand in for each other (`Custody.answerable`); any other save stays
    for its owner. A failure whose own effect is unknown records none: only its owner settles it. A key that cannot
    be read within its share of the kept write's bound leaves the row open for its owner, as an unkeyed kept row is.
    """
    from . import write_intake, write_intake_access

    try:
        started = time.monotonic()
        keyed = _queued_key(vault_root, command_name, arguments, principal, started + WRITE_BOUND_SECONDS * _KEY_SHARE)
        if keyed is None:
            return
        key, answerable = keyed
        if key[1] is None:
            return
        with _transaction(vault_root, started + WRITE_BOUND_SECONDS, prepare=True) as conn:
            _add_answer_columns(conn)
            conn.execute(
                f"CREATE INDEX IF NOT EXISTS {_FAILED_TARGET_INDEX} ON intake(target_collection, target_item) "
                f"WHERE state = '{write_intake.FAILED}' AND kept_custody = 0 AND superseded_at IS NULL "
                "AND target_collection IS NOT NULL")
            conn.execute(
                "UPDATE intake SET target_collection = ?, target_item = ?, answerable = ?, resend_digest = ? "
                f"WHERE id = ? AND state = ? AND kept_custody = 0 "
                f"AND NOT {write_intake_access.unresolved_effect_sql()}",
                (key[0], key[1], answerable, digest(arguments), intake_id, write_intake.FAILED),
            )
    except Exception:  # noqa: BLE001 - an unkeyed row stays open for its owner, as it did before
        log.debug("a failed queued save's target key could not be recorded", exc_info=True)


def _queued_key(vault_root: Path, command_name: str, arguments: Mapping[str, Any], principal: Mapping[str, Any],
                deadline: float) -> tuple[tuple[str, str | None], str] | None:
    """The resend key of a queued save and whether a later save answers it, read as the row's login and stopped at
    `deadline`."""
    from . import request_budget, write_intake, write_intake_target
    from .commands import save_custody
    from .governance.principal import request_scope

    command = write_intake.command_named(command_name)
    custody = None if command is None else save_custody(command, arguments)
    if custody is None or custody.binding == "relation_review":
        return None  # a relation review's key is its committed result, which a failed save has none of
    budget = request_budget.RequestBudget(seconds=max(0.0, deadline - time.monotonic()))
    check = request_budget.ReadCheckpoint(budget, bound_store_reads=True)
    try:
        with request_scope(write_intake.restore_principal(principal)), request_budget.checking(check):
            key = write_intake_target.key(vault_root, custody, arguments, for_resend=True)
    except request_budget.ReadBudgetExhausted:
        log.debug("a queued save's target was not read within its share of the kept write's bound")
        return None
    return None if key is None else (key, custody.answerable)


def settle_resend(vault_root: Any, command: Any, leaf: Mapping[str, Any],
                  result: Mapping[str, Any] | None = None) -> None:
    """A covered save committed: settle the open kept rows it answers (decision 15).

    The open `kept` row of the same call, scope and command closes as applied, and its arguments go,
    since the save it would redeem has landed. A queued failure of the same call closes the same way. Every other
    open `kept` row, `not_landed` row or known failure of the same target is superseded, whatever its arguments,
    when both saves stand in for each other (`Custody.answerable`): the later save is the person's answer for that
    target. The registration's other logins count as the caller when the caller may read
    stored details; otherwise only the caller's own login does (OpenSpec name-every-failed-save).
    A superseded row keeps its arguments and stays redeemable, and leaves the agent's open saves. Each
    lookup is an indexed seek, and only a hit takes the write. A miss leaves the row open for the owner.
    """
    try:
        _settle_resend(Path(vault_root), command, leaf, result)
    except Exception:  # noqa: BLE001 - settling never changes the save that committed
        log.debug("a resent save's kept row could not be settled", exc_info=True)


def _supersedable(conn: sqlite3.Connection, target: tuple[str, str | None], scope: str,
                  registration: tuple[str, str] | None, *, answers: bool,
                  leaf: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The open rows of `target` that the save just applied with `leaf` may supersede, as (id, scope).

    A row qualifies when both saves stand in for each other (`Custody.answerable`; `answers` is the applied save's),
    or, for a queued failure, when `leaf` is its own call. A kept row is
    found across the registration, by its kept index on the `kept` state alone, so the seek reads only rows that it
    supersedes. A row the owner settled as not landed is found in the caller's own scope, by the one equality seek
    that keeps unknown failures out of the read. A queued save that failed with a known effect is found by its own
    index; one with an unknown effect carries no key, because only its owner settles it. A store that cannot read
    the queued failures now (a writer holds it) leaves them for the next settle, and says so in the log.
    """
    from . import write_intake, write_intake_access

    low, high = registration if registration is not None else (scope, scope + "\0")
    answered = answerable_sql(conn, later=answers)
    seek = ("SELECT id, scope FROM intake INDEXED BY intake_kept_target WHERE target_collection = ? "
            f"AND target_item = ? AND state = ? AND superseded_at IS NULL AND kept_custody = 1 AND {answered}")
    found = [(row["id"], row["scope"]) for row in conn.execute(
        f"{seek} AND scope >= ? AND scope < ? LIMIT ?", (*target, KEPT, low, high, _SUPERSEDE_LIMIT))]
    found += [(row["id"], row["scope"]) for row in conn.execute(
        f"{seek} AND scope = ? AND {_resendable_target_sql()} = 1 LIMIT ?",
        (*target, write_intake.FAILED, scope, _SUPERSEDE_LIMIT))]
    # A store that never recorded a queued failure's key has no index: nothing to read, which is not a fault.
    if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                    (_FAILED_TARGET_INDEX,)).fetchone() is None:
        return found
    try:
        queued = conn.execute(
            f"SELECT id, principal FROM intake INDEXED BY {_FAILED_TARGET_INDEX} WHERE target_collection = ? "
            "AND target_item = ? AND state = 'failed' AND kept_custody = 0 AND superseded_at IS NULL "
            f"AND ({answered} OR resend_digest = ?) AND NOT {write_intake_access.unresolved_effect_sql()} LIMIT ?",
            (*target, digest(leaf), _SUPERSEDE_LIMIT),
        ).fetchall()
    except sqlite3.OperationalError:
        log.warning("a save's queued failures at its target could not be read; they stay for the next settle",
                    exc_info=True)
        return found
    for row in queued:
        try:
            owner = write_intake_access.recorded_scope(json.loads(row["principal"]))
        except (TypeError, ValueError):
            continue
        if low <= owner < high:
            found.append((row["id"], owner))
    return found


def _settle_resend(vault_root: Path, command: Any, leaf: Mapping[str, Any],
                   result: Mapping[str, Any] | None) -> None:
    from . import write_intake, write_intake_access, write_intake_pins, write_intake_target
    from .commands import save_custody
    from .governance import principal as principal_module

    if not write_intake.store_path(vault_root).exists():
        return  # a short-lived process with no store: nothing was ever kept here
    captured = capture(vault_root, command, leaf)
    if captured is None:
        return
    # A kept file save is found by its files' bytes, which a retry sends again under new handles.
    declared = write_intake_pins.parameters(captured.command, captured.form, captured.tool)
    argument_digest = digest(write_intake_pins.identity(captured.arguments, declared) or captured.arguments)
    where = ("scope = ? AND command = ? AND argument_digest = ? AND state = ? AND superseded_at IS NULL "
             "AND kept_custody = 1")
    values = (captured.scope, captured.command, argument_digest, KEPT)
    custody = save_custody(command, leaf)
    target = None if custody is None else write_intake_target.key(vault_root, custody, leaf, result, for_resend=True)
    keyed = custody is not None and target is not None and target[1] is not None
    # A local owner has no registration: only its own scope.
    registration = write_intake_access.registration_range(captured.scope)
    deadline = time.monotonic() + WRITE_BOUND_SECONDS
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            found = conn.execute(f"SELECT id FROM intake INDEXED BY intake_kept_attempt WHERE {where} LIMIT 1",
                                 values).fetchone()
            superseding = (_supersedable(conn, target, captured.scope, registration, answers=custody.answerable,
                                         leaf=leaf) if keyed else [])
    except FileNotFoundError:
        return  # no store yet: nothing was ever kept here
    if found is None and not superseding:
        return
    if any(scope != captured.scope for _row, scope in superseding) and not write_intake._stored_details_admitted(  # noqa: SLF001
        vault_root, principal_module.current_principal(), record=False,
    ):
        # Another login's save is the caller's to clear only where the caller may read what the notice names.
        superseding = [(row, scope) for row, scope in superseding if scope == captured.scope]
    pins: tuple[str, ...] = ()
    with _transaction(vault_root, deadline) as conn:
        now = time.time()
        if found is not None:
            settled = write_intake._json({"settled_by_resend": True})  # noqa: SLF001
            changed = conn.execute(
                "UPDATE intake SET state = ?, arguments = NULL, error_code = NULL, outcome = ?, "
                f"updated_at = ?, finished_at = ? WHERE id = ? AND {where}",
                (write_intake.APPLIED, settled, now, now, found["id"], *values),
            ).rowcount
            if changed:
                pins = write_intake_pins.drop(conn, found["id"])
        if superseding:
            # A superseded row is `kept`: a `not_landed` row or a queued failure leaves the failed saves with it,
            # and its redeem and owner review read it as every superseded row. A row that another process
            # redeemed, settled or dismissed since the read is not eligible any more and stays as it is.
            marks = ", ".join("?" for _row in superseding)
            conn.execute(
                "UPDATE intake SET superseded_at = ?, state = ?, updated_at = ? "
                f"WHERE id IN ({marks}) AND superseded_at IS NULL AND ((kept_custody = 1 AND {_resendable_target_sql()} = 1) "
                f"OR (kept_custody = 0 AND state = '{write_intake.FAILED}' "
                f"AND NOT {write_intake_access.unresolved_effect_sql()}))",
                (now, KEPT, now, *(row for row, _scope in superseding)),
            )
    write_intake_pins.release(vault_root, pins)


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
    from . import cli_ops

    try:
        refusal = cli_ops.public_refusal(error) if isinstance(error, Exception) else None
        if refusal is None or _committed(refusal) is not False:
            return
        held = refusal.get("held")
        if isinstance(held, Mapping) and held.get("held_id"):
            return
        keep_with_files(
            Path(vault_root), captured.attempted(refusal, told=False, claim_key=claim_key)
        )
    except Exception:  # noqa: BLE001 - keeping never changes what the request ends with
        log.warning("an abandoned request's input could not be kept", exc_info=True)


def _title(leaf: Mapping[str, Any]) -> str | None:
    title = leaf.get("title")
    return title if isinstance(title, str) and title.strip() else None


def mark(error: BaseException, keeping: Keeping, *, unconfirmed: str | None = None, inferred: bool = False,
         fill: str | None = None, partly: tuple[int, int] | None = None) -> None:
    """Attach what was kept to the refusal, for every surface's reply (`cli_ops.public_refusal`).

    `unconfirmed` names the save whose outcome nobody knows. Its reply leads "Not confirmed:", tells the agent to check
    before it sends again, and gives no redeem: the save may already have landed. `fill` names the redeem override
    that the agent fills with the row's current id (`Capture.fill`). `partly` counts the stored
    files of a partly saved capture, of all its files: its reply leads "Partly saved:".
    """
    from . import write_intake

    if partly is not None:
        lead = f"Partly saved: {partly[0]} of {partly[1]} files are saved."
        error.kept_lead = lead  # type: ignore[attr-defined]
        diagnostics = {"files_saved": partly[0], "files": partly[1]}
        if keeping.intake_id is not None:
            ref = write_intake.ref_for(keeping.intake_id)
            error.kept = {"ref": ref, "redeem": redeem_call(ref, fill)}  # type: ignore[attr-defined]
            error.kept_fate = f"The other files are kept as {ref}."  # type: ignore[attr-defined]
            error.kept_diagnostics = {**diagnostics, "kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        else:
            error.kept = "unavailable" if keeping.not_kept == "unavailable" else "not_kept"  # type: ignore[attr-defined]
            because = "" if keeping.not_kept == "unavailable" else f", because {_because(keeping.not_kept)}"
            error.kept_fate = f"The other files were not kept{because}. Send only those files again."  # type: ignore[attr-defined]
            error.kept_diagnostics = {**diagnostics, "not_kept": keeping.not_kept}  # type: ignore[attr-defined]
        return
    if getattr(error, "busy_answer", False):
        _mark_busy(error, keeping, fill)
        return
    if unconfirmed is not None:
        error.kept_lead = _NOT_CONFIRMED_LEAD  # type: ignore[attr-defined]
    if keeping.intake_id is not None and unconfirmed is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = {"ref": ref}  # type: ignore[attr-defined]
        found = f"{unconfirmed} appears to be there." if inferred else f"Check whether {unconfirmed} is there."
        if not person_parts_on():
            found = cloud_unknown_help(listed=not inferred, title=unconfirmed)
        error.kept_diagnostics = {  # type: ignore[attr-defined]
            "kept_state": "applied" if inferred else "outcome_unknown", "attempts": keeping.attempts,
        }
        if keeping.not_kept is not None:
            # Past a cap the row records how the save ended, without its input (`Attempt.ending`).
            because = _because(keeping.not_kept)
            error.kept_fate = (  # type: ignore[attr-defined]
                f"{found} Your input was not kept, because {because}; this save is listed as "
                f"{ref}.")
            error.kept_diagnostics["not_kept"] = keeping.not_kept  # type: ignore[attr-defined]
            return
        error.kept_fate = f"{found} Your input is kept as {ref}."  # type: ignore[attr-defined]
        return
    if keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = {"ref": ref, "redeem": redeem_call(ref, fill)}  # type: ignore[attr-defined]
        error.kept_fate = f"Your input is kept as {ref}."  # type: ignore[attr-defined]
        if fill is not None:
            error.kept_fate += f" {fill_sentence(fill)}"  # type: ignore[attr-defined]
        error.kept_diagnostics = {"kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        return
    # An unconfirmed save may have landed, so a resend there waits for the agent's own check.
    resend = f"Check whether {unconfirmed} is there before you send it again." if unconfirmed is not None else _RESEND
    if unconfirmed is not None and not person_parts_on():
        resend = cloud_unknown_help(listed=False, title=unconfirmed)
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


def _mark_busy(error: BaseException, keeping: Keeping, fill: str | None) -> None:
    """Mark the busy answer (`save_answer.busy_answer`): the reply resends, so it names no redeem sentence.

    `agent_refusal.reply` leads it with the busy sentence, and puts what was kept in the diagnostics.
    """
    from . import write_intake

    if keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = {"ref": ref, "redeem": redeem_call(ref, fill)}  # type: ignore[attr-defined]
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
