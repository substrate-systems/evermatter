"""Transactional capacity accounting for durable write intake."""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass

_ENVELOPE_COLUMNS = ("arguments", "principal", "surface", "input_manifest")
#: The columns whose change moves a row's admission charge. The kept-custody mark, the superseded mark and the
#: pinned bytes are listed because SQLite runs an `AFTER UPDATE OF` trigger only when a listed column is set.
_CHARGE_COLUMNS = ("seq", "state", *_ENVELOPE_COLUMNS, "kept_custody", "superseded_at", "pinned_bytes")  # nosemgrep: ep-word-set -- intake column names, fixed by its schema.
#: The admission charge formula. Version 1, before kept saves, has no column; a row with the kept-custody mark
#: charges nothing from version 2. A store at another version gets the current triggers and a batched recount.
FORMULA_VERSION = 2


class CapacityNotReady(RuntimeError):
    """The intake cannot yet prove its retained capacity."""


@dataclass(frozen=True, slots=True)
class CapacityUsage:
    open_saves: int
    envelope_bytes: int
    original_bytes: int

    @property
    def retained_bytes(self) -> int:
        return self.envelope_bytes + self.original_bytes


def _installed(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'intake_admission_totals'"
    ).fetchone() is not None


def ready(conn: sqlite3.Connection) -> bool:
    """Has the intake enrolled all of its older rows?"""
    return _installed(conn) and conn.execute(
        "SELECT 1 FROM intake_admission_totals WHERE id = 1 AND cursor = ceiling"
    ).fetchone() is not None


def usage(conn: sqlite3.Connection) -> CapacityUsage:
    """Read both totals from the same SQLite snapshot, or report incomplete accounting."""
    if _installed(conn):
        totals = conn.execute(
            "SELECT open_saves, envelope_bytes, originals.bytes FROM intake_admission_totals AS admission "
            "JOIN intake_input_totals AS originals ON originals.id = admission.id "
            "WHERE admission.id = 1 AND cursor = ceiling"
        ).fetchone()
        if totals is not None:
            return CapacityUsage(*totals)
    raise CapacityNotReady("intake capacity accounting is incomplete")


def fits(conn: sqlite3.Connection, *, max_open: int, max_bytes: int) -> bool:
    """Check the inclusive limits after a proposed insert, before its transaction commits."""
    current = usage(conn)
    return current.open_saves <= max_open and current.retained_bytes <= max_bytes


#: The open saves one login may hold before the service verifies it. They are stored before the issuer check,
#: so without this bound one login whose check cannot finish could fill the queue that other logins share.
_UNVERIFIED_PER_LOGIN = 8


def _open_rows(open_states: tuple[str, ...]) -> str:
    """The open-state predicate with the states as SQL literals, built from the caller's single set of open states.

    SQLite uses the partial index only when a query repeats its predicate literally, so a bound parameter would scan.
    A changed set leaves an older index unused, never a wrong count.
    """
    return "state IN ({})".format(", ".join("'" + state.replace("'", "''") + "'" for state in open_states))


def unverified_limit() -> int:
    """The configured bound on one login's open saves that are stored before its login is verified."""
    try:
        value = int(os.environ.get("EVERMATTER_WRITE_INTAKE_MAX_UNVERIFIED_PER_LOGIN", str(_UNVERIFIED_PER_LOGIN)))
    except ValueError:
        return _UNVERIFIED_PER_LOGIN
    return value if 0 < value < 2**63 else _UNVERIFIED_PER_LOGIN


def hold_unverified(conn: sqlite3.Connection, intake_id: str, login: str, open_states: tuple[str, ...]) -> bool:
    """Mark a new save as stored before its login was verified, in the caller's write transaction.

    Returns whether `login` stays within `unverified_limit` with this save; the caller rolls back when it does not.
    """
    if "unverified_login" not in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute("ALTER TABLE intake ADD COLUMN unverified_login TEXT")
    open_rows = _open_rows(open_states)
    conn.execute("CREATE INDEX IF NOT EXISTS intake_unverified_open ON intake(unverified_login) "
                 f"WHERE unverified_login IS NOT NULL AND {open_rows}")
    conn.execute("UPDATE intake SET unverified_login = ? WHERE id = ?", (login, intake_id))
    held = conn.execute(f"SELECT COUNT(*) FROM intake WHERE unverified_login = ? AND {open_rows}",
                        (login,)).fetchone()[0]
    return held <= unverified_limit()


def forget_unverified(conn: sqlite3.Connection, login: str, open_states: tuple[str, ...]) -> None:
    """Clear `login`'s marks after the issuer verified it, so the bound counts only saves stored since then."""
    if "unverified_login" in {row[1] for row in conn.execute("PRAGMA table_info(intake)")}:
        conn.execute(f"UPDATE intake SET unverified_login = NULL WHERE unverified_login = ? AND {_open_rows(open_states)}",
                     (login,))


def _open_charge(row: str, open_states: str) -> str:
    # A kept row counts in the kept totals instead (`write_intake_kept`).
    return f"({row}.kept_custody = 0 AND {row}.state IN (SELECT value FROM json_each({open_states})))"


def _envelope_charge(row: str) -> str:
    total = " + ".join(f"COALESCE(length(CAST({row}.{column} AS BLOB)), 0)" for column in _ENVELOPE_COLUMNS)
    return f"(CASE WHEN {row}.kept_custody = 0 THEN {total} ELSE 0 END)"


def _enrolled_charge(row: str, charge: str) -> str:
    return f"CASE WHEN {row}.seq <= cursor OR {row}.seq > ceiling THEN {charge} ELSE 0 END"


def _install(conn: sqlite3.Connection, open_states: str) -> None:
    conn.execute(
        "CREATE TABLE intake_admission_totals ("
        "id INTEGER PRIMARY KEY CHECK(id = 1), cursor INTEGER NOT NULL, ceiling INTEGER NOT NULL, "
        "open_states TEXT NOT NULL, open_saves INTEGER NOT NULL CHECK(open_saves >= 0), "
        "envelope_bytes INTEGER NOT NULL CHECK(envelope_bytes >= 0), version INTEGER NOT NULL DEFAULT 1)"
    )
    conn.execute(
        "INSERT INTO intake_admission_totals (id, cursor, ceiling, open_states, open_saves, envelope_bytes, version) "
        "VALUES (1, 0, COALESCE((SELECT MAX(seq) FROM intake), 0), ?, 0, 0, ?)", (open_states, FORMULA_VERSION),
    )
    _install_triggers(conn)


def _install_triggers(conn: sqlite3.Connection) -> None:
    for name in ("intake_admission_insert", "intake_admission_update", "intake_admission_delete"):
        conn.execute(f"DROP TRIGGER IF EXISTS {name}")
    # All newer writes count immediately. The backfill charges each older row once at its current value.
    new_open = _enrolled_charge("NEW", _open_charge("NEW", "open_states"))
    old_open = _enrolled_charge("OLD", _open_charge("OLD", "open_states"))
    new_bytes = _enrolled_charge("NEW", _envelope_charge("NEW"))
    old_bytes = _enrolled_charge("OLD", _envelope_charge("OLD"))

    conn.execute(
        "CREATE TRIGGER intake_admission_insert AFTER INSERT ON intake BEGIN "
        f"UPDATE intake_admission_totals SET open_saves = open_saves + {new_open}, "
        f"envelope_bytes = envelope_bytes + {new_bytes} WHERE id = 1; END"
    )
    conn.execute(  # SQL column names come from the fixed intake schema.
        f"CREATE TRIGGER intake_admission_update AFTER UPDATE OF {', '.join(_CHARGE_COLUMNS)} "
        "ON intake BEGIN "
        f"UPDATE intake_admission_totals SET open_saves = open_saves + {new_open} - {old_open}, "
        f"envelope_bytes = envelope_bytes + {new_bytes} - {old_bytes} WHERE id = 1; END"
    )
    conn.execute(
        "CREATE TRIGGER intake_admission_delete AFTER DELETE ON intake BEGIN "
        f"UPDATE intake_admission_totals SET open_saves = open_saves - {old_open}, "
        f"envelope_bytes = envelope_bytes - {old_bytes} WHERE id = 1; END"
    )


def formula_current(conn: sqlite3.Connection) -> bool:
    """Do the admission totals charge by this release's formula? True while they are not installed."""
    if not _installed(conn):
        return True
    try:
        row = conn.execute("SELECT version FROM intake_admission_totals WHERE id = 1").fetchone()
    except sqlite3.OperationalError:
        return False
    return row is not None and row[0] == FORMULA_VERSION


def upgrade_formula(conn: sqlite3.Connection) -> None:
    """Replace the admission triggers of an older formula and restart the batched recount, in one transaction.

    Until the recount reaches the ceiling, `ready` is False, so early receipts mode answers that the intake is
    checking its retained capacity.
    """
    if formula_current(conn):
        return
    if "version" not in {row[1] for row in conn.execute("PRAGMA table_info(intake_admission_totals)")}:
        conn.execute("ALTER TABLE intake_admission_totals ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    _install_triggers(conn)
    conn.execute(
        "UPDATE intake_admission_totals SET cursor = 0, ceiling = COALESCE((SELECT MAX(seq) FROM intake), 0), "
        "open_saves = 0, envelope_bytes = 0, version = ? WHERE id = 1", (FORMULA_VERSION,),
    )


def advance(conn: sqlite3.Connection, open_states: tuple[str, ...], *, batch_rows: int = 16) -> bool:
    """Install the accounting and enrol up to one batch inside the caller's write transaction."""
    from . import write_intake_kept

    if not conn.in_transaction:
        raise RuntimeError("intake capacity enrollment requires a write transaction")
    if batch_rows < 1:
        raise ValueError("intake capacity batch size must be positive")
    states = json.dumps(sorted(open_states))
    # The formula reads the kept-custody mark, so the kept columns come first; an older formula is replaced here.
    write_intake_kept.ensure_schema(conn)
    if not _installed(conn):
        _install(conn, states)
    cursor, ceiling, recorded_states = conn.execute(
        "SELECT cursor, ceiling, open_states FROM intake_admission_totals WHERE id = 1"
    ).fetchone()
    if recorded_states != states:
        raise CapacityNotReady("intake open states changed during capacity accounting")
    if cursor == ceiling:
        return True

    last, count, open_saves, envelope_bytes = conn.execute(
        "SELECT MAX(seq), COUNT(*), COALESCE(SUM(open_charge), 0), COALESCE(SUM(envelope_charge), 0) "
        f"FROM (SELECT seq, {_open_charge('intake', '?')} AS open_charge, "
        f"{_envelope_charge('intake')} AS envelope_charge FROM intake "
        "WHERE seq > ? AND seq <= ? ORDER BY seq LIMIT ?)",  # noqa: S608 - Fixed schema columns and bound values.
        (states, cursor, ceiling, batch_rows),
    ).fetchone()
    end = ceiling if count < batch_rows else last
    conn.execute(
        "UPDATE intake_admission_totals SET cursor = ?, open_saves = open_saves + ?, "
        "envelope_bytes = envelope_bytes + ? WHERE id = 1", (end, open_saves, envelope_bytes),
    )
    return end == ceiling
