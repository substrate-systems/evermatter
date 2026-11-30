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
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

log = logging.getLogger(__name__)

KEPT = "kept"
REDEEMING = "redeeming"
#: The states a kept row moves through before it is applied, failed or dismissed.
KEPT_STATES = (KEPT, REDEEMING)
#: A reply that named the row leaves it out of the notice for the implicit retry window.
GRACE_SECONDS = 600.0
#: The kept write's own wait, inside the write budget; a miss answers `kept: unavailable`.
WRITE_BOUND_SECONDS = 0.2
#: The charge formula of the kept totals. A store whose totals carry another version is recounted.
FORMULA_VERSION = 1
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
)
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


_MISSES_LOCK = threading.Lock()
#: Events since this process started, for the operator's alert: `unavailable` and each cap.
MISSES: dict[str, int] = {}


def _count_miss(cause: str) -> None:
    with _MISSES_LOCK:
        MISSES[cause] = MISSES.get(cause, 0) + 1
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
    return f"(CASE WHEN {row}.kept_custody = 1 AND {row}.superseded_at IS NULL THEN 1 ELSE 0 END)"


def _kept_bytes(row: str) -> str:
    return (f"(CASE WHEN {row}.kept_custody = 1 THEN COALESCE(length(CAST({row}.arguments AS BLOB)), 0) "
            f"+ COALESCE({row}.pinned_bytes, 0) ELSE 0 END)")


def _charge(row: str, sign: str) -> list[str]:
    # One statement per totals row: the row's scope and the cell. A row without the mark charges zero.
    statements = []
    for key in (f"COALESCE({row}.scope, '')", f"'{_CELL}'"):
        statements.append(f"INSERT OR IGNORE INTO intake_kept_totals (scope, kept_rows, kept_bytes, version) "
                          f"SELECT {key}, 0, 0, {FORMULA_VERSION} WHERE {row}.kept_custody = 1")
        statements.append(f"UPDATE intake_kept_totals SET kept_rows = kept_rows {sign} {_kept_rows(row)}, "
                          f"kept_bytes = kept_bytes {sign} {_kept_bytes(row)} "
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


def _recount(conn: sqlite3.Connection) -> None:
    """Rewrite the kept totals from one aggregate over the marked rows; the kept caps bound it."""
    conn.execute("DELETE FROM intake_kept_totals")
    conn.execute(
        "INSERT INTO intake_kept_totals (scope, kept_rows, kept_bytes, version) "
        f"SELECT COALESCE(scope, ''), SUM({_kept_rows('intake')}), SUM({_kept_bytes('intake')}), ? "
        "FROM intake INDEXED BY intake_kept_mark WHERE kept_custody = 1 GROUP BY COALESCE(scope, '')",
        (FORMULA_VERSION,),
    )
    conn.execute(
        "INSERT INTO intake_kept_totals (scope, kept_rows, kept_bytes, version) "
        "SELECT ?, COALESCE(SUM(kept_rows), 0), COALESCE(SUM(kept_bytes), 0), ? FROM intake_kept_totals",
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
    """Install the kept columns, the change sequence, the kept totals and their triggers.

    Runs inside the caller's write transaction, in every mode: the admission enrolment returns at once
    outside early receipts mode, so the kept caps cannot depend on it. A store whose kept totals carry
    another formula version gets the current triggers and a recount in the same transaction.
    """
    from . import write_intake_capacity

    if ready(conn) and write_intake_capacity.formula_current(conn):
        return
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    for name, declaration in _COLUMNS:
        if name not in present:
            conn.execute(f"ALTER TABLE intake ADD COLUMN {name} {declaration}")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_change_sequence ("
                 "id INTEGER PRIMARY KEY CHECK(id = 1), value INTEGER NOT NULL)")
    conn.execute("INSERT OR IGNORE INTO intake_change_sequence (id, value) VALUES (1, 0)")
    conn.execute("CREATE TABLE IF NOT EXISTS intake_kept_totals (scope TEXT PRIMARY KEY, "
                 "kept_rows INTEGER NOT NULL, kept_bytes INTEGER NOT NULL, version INTEGER NOT NULL)")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_mark ON intake(scope) WHERE kept_custody = 1")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_attempt ON intake(scope, command, argument_digest) "
                 "WHERE argument_digest IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_kept_target "
                 "ON intake(target_collection, target_item, state, scope) WHERE target_collection IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS intake_claim_key ON intake(claim_key) WHERE claim_key IS NOT NULL")
    if not ready(conn):
        _install_triggers(conn)
        _recount(conn)
    write_intake_capacity.upgrade_formula(conn)


def bump_sequence(conn: sqlite3.Connection) -> int:
    """Advance the intake change sequence inside the caller's write transaction; returns the new value."""
    return conn.execute(
        "UPDATE intake_change_sequence SET value = value + 1 WHERE id = 1 RETURNING value"
    ).fetchone()[0]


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
    target: tuple[Any, ...] = ()
    claim_key: str | None = None
    #: A reply names the row: it waits out the grace before the notice counts it.
    told: bool = True
    state: str = KEPT
    title: str | None = None


def keep(vault_root: Path, attempt: Attempt, *, bound: float = WRITE_BOUND_SECONDS,
         limits: Limits | None = None) -> Keeping:
    """Write one exit's row: a new `kept` row, or one more attempt on an identical open row.

    Never raises for a store fault: a miss within `bound` is `unavailable` and is counted.
    """
    from . import write_intake

    encoded = write_intake._json(attempt.arguments)  # noqa: SLF001
    size = len(encoded.encode("utf-8"))
    if size > write_intake.MAX_ARGUMENT_BYTES:
        _count_miss("too_large")
        return Keeping(None, not_kept="too_large")
    limits = limits or Limits.configured()
    try:
        try:
            return _keep(vault_root, attempt, encoded, size, time.monotonic() + bound, limits)
        except _NotPrepared:
            # Once in a store's life: creating it or adding the kept schema takes longer than the bound, and
            # failing open there would lose the first refused input of every new store.
            _prepare(vault_root)
            return _keep(vault_root, attempt, encoded, size, time.monotonic() + bound, limits)
    except Exception:  # noqa: BLE001 - keeping fails open: the refusal still answers
        log.debug("a refused save's input could not be kept", exc_info=True)
        _count_miss("unavailable")
        return Keeping(None, not_kept="unavailable")


class _NotPrepared(Exception):
    """The store does not exist yet, or lacks this release's kept schema."""


def _prepare(vault_root: Path) -> None:
    """Create the store or bring it to the kept schema, under the intake's own store wait."""
    from . import write_intake

    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    with ExitStack() as active:
        try:
            conn = active.enter_context(write_intake._write(vault_root, deadline=deadline,  # noqa: SLF001
                                                            work_deadline=deadline))
        except FileNotFoundError:
            conn = active.enter_context(write_intake._write(vault_root, create=True, deadline=deadline,  # noqa: SLF001
                                                            work_deadline=deadline))
        ensure_schema(conn)


@contextmanager
def _transaction(vault_root: Path, deadline: float) -> Iterator[sqlite3.Connection]:
    """A bounded write transaction on a store at this release's kept schema."""
    from . import write_intake, write_intake_capacity

    with ExitStack() as active:
        try:
            conn = active.enter_context(write_intake._write(vault_root, deadline=deadline,  # noqa: SLF001
                                                            work_deadline=deadline))
        except FileNotFoundError:
            raise _NotPrepared from None
        if not (ready(conn) and write_intake_capacity.formula_current(conn)):
            raise _NotPrepared
        yield conn


def _keep(vault_root: Path, attempt: Attempt, encoded: str, size: int, deadline: float,
          limits: Limits) -> Keeping:
    from . import write_intake

    with _transaction(vault_root, deadline) as conn:
        now = time.time()
        argument_digest = digest(attempt.arguments)
        told_at = now if attempt.told else None
        error = write_intake._report_json(dict(attempt.error))  # noqa: SLF001
        existing = conn.execute(
            "SELECT id, attempt_count FROM intake INDEXED BY intake_kept_attempt "
            "WHERE scope = ? AND command = ? AND argument_digest = ? AND state = ? AND superseded_at IS NULL "
            "AND kept_custody = 1 LIMIT 1",
            (attempt.scope, attempt.command, argument_digest, attempt.state),
        ).fetchone()
        if existing is not None:
            conn.execute(
                "UPDATE intake SET attempt_count = attempt_count + 1, error_code = ?, error = ?, updated_at = ?, "
                "told_at = COALESCE(?, told_at) WHERE id = ?",
                (attempt.error_code, error, now, told_at, existing["id"]),
            )
            bump_sequence(conn)
            return Keeping(existing["id"], attempts=existing["attempt_count"] + 1)
        scope_totals, cell_totals = _totals(conn, attempt.scope)
        full = _full(limits, scope_totals, cell_totals, size)
        if full is not None:
            _count_miss(full)
            return Keeping(None, not_kept=full)
        intake_id = uuid.uuid4().hex
        collection, item = (tuple(attempt.target) + (None, None))[:2]
        seq = conn.execute(
            "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
            "next_attempt_at, error_code, error, finished_at, argument_form, argument_digest, attempt_count, "
            "scope, target_collection, target_item, claim_key, told_at, kept_custody) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 1)",
            (
                intake_id, attempt.command, encoded, write_intake._json(dict(attempt.principal)),  # noqa: SLF001
                write_intake._json(dict(attempt.surface)) if attempt.surface else None,  # noqa: SLF001
                attempt.state, now, now, now, attempt.error_code, error,
                now if attempt.state == write_intake.FAILED else None,
                attempt.form, argument_digest, attempt.scope,
                _key_text(collection), _key_text(item), attempt.claim_key, told_at,
            ),
        ).lastrowid
        if attempt.title:
            write_intake._add_titles(conn)  # noqa: SLF001
            conn.execute("INSERT INTO intake_titles (seq, title) VALUES (?, ?)", (seq, attempt.title))
        bump_sequence(conn)
        return Keeping(intake_id, attempts=1)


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
    "too_large": "it is larger than the 4 MiB a kept save may hold",
}
_RESEND = "Send the save again with the correction."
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


def redeem_call(ref: str) -> dict[str, Any]:
    return {"tool": REDEEM_TOOL, "arguments": {"operation": REDEEM_OPERATION, "arguments": {"ref": ref}}}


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


def keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: BaseException) -> None:
    """Keep the input of one refused covered save, and mark `error` with what was kept.

    The seam's one writer for a synchronous exit. It keeps nothing inside an intake replay (the replay's own row is
    the entry), for a caller whose authority the intake may not replay (a delegated session has no stored
    principal, so no scope), for a fault without a code, for a refusal that wrote a held candidate, and for a save
    whose outcome is committed or not yet known, nor on a Cloud cell that serves read-only. Authority refusals
    come before this seam (the credential and owner checks in the transport, the Cloud read-only guard outside
    it), so a refusal that reaches it is the owner's own. Never raises.
    """
    try:
        _keep_exit(vault_root, command, leaf, error)
    except Exception:  # noqa: BLE001 - keeping never changes the refusal it rides on
        log.warning("a refused save's exit could not be recorded", exc_info=True)


def _keep_exit(vault_root: Any, command: Any, leaf: Mapping[str, Any], error: BaseException) -> None:
    from . import cli_ops, cloud_cell, write_intake, write_intake_access
    from .commands import save_custody
    from .governance import principal as principal_module
    from .governance.egress import is_vault_root

    if getattr(error, "kept", None) is not None or write_intake._REPLAY.get() is not None:  # noqa: SLF001
        return
    if cloud_cell.cloud_read_only_enabled():
        # A read-only cell refuses every write on authority; a typed refusal reaches here without that guard.
        return
    if not is_vault_root(vault_root) or not isinstance(error, Exception):
        return
    principal = write_intake.principal_record(principal_module.current_principal())
    if principal is None:
        return
    scope = write_intake_access.recorded_scope(principal)
    if not write_intake_access.scopes(principal):
        return
    refusal = cli_ops.public_refusal(error)
    if refusal is None or _committed(refusal) is not False:
        return
    held = refusal.get("held")
    if isinstance(held, Mapping) and held.get("held_id"):
        return
    custody = save_custody(command, leaf)
    if custody is None:
        return
    form, stored, tool = _stored_call(command, leaf)
    attempt = Attempt(
        command=command.name, arguments=stored, form=form, principal=principal,
        surface={**(write_intake.surface_record() or {}), **({"tool": tool} if tool else {})} or None,
        scope=scope, error_code=str(refusal.get("code") or "OP_ERROR"),
        error={key: refusal[key] for key in ("code", "message", "remediation") if refusal.get(key) is not None},
        target=custody.target_values(leaf), title=_title(leaf),
    )
    mark(error, keep(Path(vault_root), attempt))


def _title(leaf: Mapping[str, Any]) -> str | None:
    title = leaf.get("title")
    return title if isinstance(title, str) and title.strip() else None


def mark(error: BaseException, keeping: Keeping) -> None:
    """Attach what was kept to the refusal, for every surface's reply (`cli_ops.public_refusal`)."""
    from . import write_intake

    if keeping.intake_id is not None:
        ref = write_intake.ref_for(keeping.intake_id)
        error.kept = {"ref": ref, "redeem": redeem_call(ref)}  # type: ignore[attr-defined]
        error.kept_fate = f"Your input is kept as {ref}."  # type: ignore[attr-defined]
        error.kept_diagnostics = {"kept_state": KEPT, "attempts": keeping.attempts}  # type: ignore[attr-defined]
        return
    if keeping.not_kept == "unavailable":
        error.kept = "unavailable"  # type: ignore[attr-defined]
        error.kept_fate = f"{_UNAVAILABLE} {_RESEND}"  # type: ignore[attr-defined]
    else:
        error.kept = "not_kept"  # type: ignore[attr-defined]
        full = f" {_FULL_ON_PERSONAL}" if keeping.not_kept != "too_large" and _personal() else ""
        error.kept_fate = (  # type: ignore[attr-defined]
            f"Your input was not kept, because {_NOT_KEPT_BECAUSE[keeping.not_kept]}. {_RESEND}{full}"
        )
    error.kept_diagnostics = {"not_kept": keeping.not_kept}  # type: ignore[attr-defined]
