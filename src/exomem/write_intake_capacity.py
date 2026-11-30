"""Transactional capacity accounting for durable write intake."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

_ENVELOPE_COLUMNS = ("arguments", "principal", "surface", "input_manifest")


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


def _open_charge(row: str, open_states: str) -> str:
    return f"({row}.state IN (SELECT value FROM json_each({open_states})))"


def _envelope_charge(row: str) -> str:
    return " + ".join(f"COALESCE(length(CAST({row}.{column} AS BLOB)), 0)" for column in _ENVELOPE_COLUMNS)


def _enrolled_charge(row: str, charge: str) -> str:
    return f"CASE WHEN {row}.seq <= cursor OR {row}.seq > ceiling THEN {charge} ELSE 0 END"


def _install(conn: sqlite3.Connection, open_states: str) -> None:
    conn.execute(
        "CREATE TABLE intake_admission_totals ("
        "id INTEGER PRIMARY KEY CHECK(id = 1), cursor INTEGER NOT NULL, ceiling INTEGER NOT NULL, "
        "open_states TEXT NOT NULL, open_saves INTEGER NOT NULL CHECK(open_saves >= 0), "
        "envelope_bytes INTEGER NOT NULL CHECK(envelope_bytes >= 0))"
    )
    conn.execute(
        "INSERT INTO intake_admission_totals (id, cursor, ceiling, open_states, open_saves, envelope_bytes) "
        "VALUES (1, 0, COALESCE((SELECT MAX(seq) FROM intake), 0), ?, 0, 0)", (open_states,),
    )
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
        f"CREATE TRIGGER intake_admission_update AFTER UPDATE OF seq, state, {', '.join(_ENVELOPE_COLUMNS)} "
        "ON intake BEGIN "
        f"UPDATE intake_admission_totals SET open_saves = open_saves + {new_open} - {old_open}, "
        f"envelope_bytes = envelope_bytes + {new_bytes} - {old_bytes} WHERE id = 1; END"
    )
    conn.execute(
        "CREATE TRIGGER intake_admission_delete AFTER DELETE ON intake BEGIN "
        f"UPDATE intake_admission_totals SET open_saves = open_saves - {old_open}, "
        f"envelope_bytes = envelope_bytes - {old_bytes} WHERE id = 1; END"
    )


def advance(conn: sqlite3.Connection, open_states: tuple[str, ...], *, batch_rows: int = 16) -> bool:
    """Install the accounting and enrol up to one batch inside the caller's write transaction."""
    if not conn.in_transaction:
        raise RuntimeError("intake capacity enrollment requires a write transaction")
    if batch_rows < 1:
        raise ValueError("intake capacity batch size must be positive")
    states = json.dumps(sorted(open_states))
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
