"""Hold a refused save's input in the claim store when the intake store misses its bound.

A refusal ends the save's claim, which held the input while the command ran, and the seam then writes the `kept` row
in another database. When that write misses its bound, one row with the state `held` in the claim store takes the input
instead, under the id that the later intake row will have, so the reply can name it. The sweep turns each held row into
the row that was missed, and a read, a redeem or a dismissal of the id by its own login does that first
(OpenSpec keep-every-write-attempt, decision 20).

A move takes two databases, so its steps have a fixed order. The mover takes the intake's write lock, looks again
whether the held row still exists, writes the intake row, commits, and only then deletes the held row. A dismissal
deletes the intake row only after the held row is gone. A slow mover therefore finds no held row after a dismissal,
and it brings no dismissed row back.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .write_intake_kept import Attempt, Keeping

log = logging.getLogger(__name__)

#: The most inputs that the claim store holds at once. Past it a miss is a miss.
LIMIT = 64
#: How long a read, a redeem or a dismissal waits for the intake to take the held input that it names.
_MOVE_SECONDS = 1.0
_STATE = "held"
#: The namespace of a held row's key. No call derives a key in it, so a held row never meets a call.
_KEY = "held:"
_HELD = f"receipt_root = ? AND arguments IS NOT NULL AND state = '{_STATE}'"


@dataclass(frozen=True, slots=True)
class _Held:
    """One held input, as the claim store's `arguments` column stores it."""

    id: str
    #: The time of the refusal, which dates the later row.
    refused_at: float
    attempt: Attempt
    #: The digest that the same call has when it is sent again (`Attempt.identity`).
    resend_digest: str
    #: The two identities of the same call: the claim that it takes, and its origin in the queue.
    resend_claim: str | None
    origin: str | None
    #: The call had files. A link can serve other bytes later, so a landing that lost its answer proves nothing about them.
    files: bool

    def encode(self) -> str:
        from . import write_intake

        return write_intake._json(asdict(self))  # noqa: SLF001

    @classmethod
    def decode(cls, text: str) -> _Held:
        from .write_intake_kept import Attempt

        data = json.loads(text)
        stored = data.pop("attempt")
        for name in ("target", "resolved_target"):
            stored[name] = tuple(stored[name]) if stored[name] is not None else None
        known = {field.name for field in fields(Attempt)}
        return cls(attempt=Attempt(**{name: value for name, value in stored.items() if name in known}), **data)


def _root(vault_root: Path) -> str:
    return str(Path(vault_root).resolve(strict=False))


# --------------------------------------------------------------------------- hold


def keep(vault_root: Path, attempt: Attempt, *, resend_claim: str | None, note: Any = None) -> Keeping:
    """`write_intake_kept.keep_with_files`, where a write that misses its bound holds the input instead.

    `note` is what the call did so far (`writer_lease.commit_note`), for a caller outside the call's context.
    """
    from . import write_intake_kept, writer_lease

    refused_at = time.time()
    keeping = write_intake_kept.keep_with_files(vault_root, replace(attempt, held_on_miss=True))
    if keeping.not_kept != "unavailable":
        return keeping
    try:
        held = _hold(vault_root, attempt, keeping.missed, refused_at, resend_claim, note or writer_lease.commit_note())
    except Exception as error:  # noqa: BLE001 - both stores missed: the refusal still answers, and says so
        log.warning("a refused save's input could not be held either: %s", type(error).__name__)
        held = None
    if held is None:
        write_intake_kept._count_miss("unavailable")  # noqa: SLF001 - the miss of both stores is one lost input
        return keeping
    return held


def _hold(vault_root: Path, attempt: Attempt, missed: Attempt | None, refused_at: float,
          resend_claim: str | None, note: Any) -> Keeping | None:
    """Insert the held row of a missed write; None when no more may be held or the arguments are too large."""
    from . import write_intake, write_intake_kept, write_intake_pins, writer_lease

    if len(write_intake._json(attempt.arguments).encode("utf-8")) > write_intake.MAX_ARGUMENT_BYTES:  # noqa: SLF001
        return None
    if missed is None or missed.target is None:
        # The write ended before it read its target. A guard read at the move could allow a redeem over a newer change.
        deadline = time.monotonic() + write_intake_kept.WRITE_BOUND_SECONDS * write_intake_kept._KEY_SHARE  # noqa: SLF001
        target, guard, resolved = write_intake_kept._written_key(vault_root, attempt, deadline)  # noqa: SLF001
    else:
        target, guard, resolved = missed.target, missed.guard, missed.resolved_target
    declared = write_intake_pins.parameters(attempt.command, attempt.form, (attempt.surface or {}).get("tool"))
    files = bool(write_intake_pins.files_sent(attempt.arguments, declared))
    identity = write_intake_pins.identity(attempt.arguments, declared) if files else None
    held = _Held(
        id=uuid.uuid4().hex, refused_at=refused_at,
        attempt=replace(attempt, target=target or (), guard=guard, resolved_target=resolved),
        resend_digest=write_intake_kept.digest(identity if identity is not None else attempt.arguments),
        resend_claim=resend_claim, origin=_origin(note), files=files,
    )
    held_id = _insert(writer_lease.get_manager().idempotency, _root(vault_root), held)
    return None if held_id is None else write_intake_kept.Keeping(held_id, attempts=1, held=True, files_left=files)


def _origin(note: Any) -> str | None:
    try:
        return None if note is None or note.origin is None else note.origin()
    except Exception:  # noqa: BLE001 - without it only the call's claim tells that the same call was sent again
        log.debug("a held save's queue identity could not be derived", exc_info=True)
        return None


def _insert(store: Any, root: str, held: _Held) -> str | None:
    """Insert the row within the bound of a busy answer; the id that holds the attempt, or None past `LIMIT`."""
    from . import write_intake_kept

    text = held.encode()
    attempt_id = held.attempt.write_attempt or held.id
    deadline = time.monotonic() + write_intake_kept.WRITE_BOUND_SECONDS
    with store._connect(timeout=write_intake_kept.WRITE_BOUND_SECONDS) as conn:  # noqa: SLF001
        left = max(0.0, deadline - time.monotonic())
        conn.execute(f"PRAGMA busy_timeout={int(left * 1000)}")
        conn.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            f"SELECT key, digest FROM mutations INDEXED BY mutations_open_input WHERE arguments IS NOT NULL "
            f"AND state = '{_STATE}'").fetchall()
        for key, digest in rows:
            if digest == attempt_id:
                return key.removeprefix(_KEY)  # the other writer of this late refusal came first
        if len(rows) >= LIMIT:
            return None
        conn.execute(
            "INSERT INTO mutations (key, digest, state, updated_at, arguments, receipt_root) VALUES (?, ?, ?, ?, ?, ?)",
            (_KEY + held.id, attempt_id, _STATE, held.refused_at, text, root),
        )
        if time.monotonic() >= deadline:
            raise TimeoutError
        conn.set_progress_handler(None, 0)
    return held.id


# --------------------------------------------------------------------------- move


def sweep(root: Path, store: Any) -> int:
    """Turn every held row of the vault into its intake row; how many left the claim store."""
    moved = 0
    for key in _keys(store, root):
        try:
            moved += _move(root, store, key)
        except Exception:  # noqa: BLE001 - the row stays held, and one bad row never stops the others
            log.warning("a held input could not be moved to the intake", exc_info=True)
    return moved


def _keys(store: Any, vault_root: Path) -> list[str]:
    if not store.path.exists():
        return []
    return [row[0] for row in _rows(
        store, f"SELECT key FROM mutations INDEXED BY mutations_open_input WHERE {_HELD} ORDER BY updated_at LIMIT ?",
        (_root(vault_root), LIMIT))]


def _read(store: Any, vault_root: Path, key: str) -> str | None:
    """The stored text of a held row, or None when it is gone. It never waits for the claim store's writer."""
    if not store.path.exists():
        return None
    rows = _rows(store, f"SELECT arguments FROM mutations WHERE key = ? AND {_HELD}", (key, _root(vault_root)))
    return rows[0][0] if rows else None


def _rows(store: Any, sql: str, parameters: tuple[Any, ...]) -> list[tuple[Any, ...]]:
    with store._connect(timeout=_MOVE_SECONDS, read_only=True) as conn:  # noqa: SLF001
        return conn.execute(sql, parameters).fetchall()


def _move(vault_root: Path, store: Any, key: str, *, seconds: float | None = None) -> bool:
    """Write the held row's intake row, or nothing where the same call landed or waits, then delete the held row.

    Returns whether this call found the held row and settled it. A mover that finds the promised id takes the move as
    done, so a repeat after a crash and two movers at once give one row.
    """
    from . import write_intake, write_intake_kept

    text = _read(store, vault_root, key)
    if text is None:
        return False
    held = _Held.decode(text)
    if not write_intake.store_path(vault_root).exists():
        write_intake_kept._create_store(vault_root)  # noqa: SLF001
    seconds = write_intake._STORE_TIMEOUT_SECONDS if seconds is None else seconds  # noqa: SLF001
    with write_intake_kept._transaction(vault_root, time.monotonic() + seconds, prepare=True) as conn:  # noqa: SLF001
        if _read(store, vault_root, key) is None:
            return False  # another mover finished, and its row may be dismissed already
        if not _settled(conn, store, held):
            _place(conn, held)
    _delete(store, key, seconds)
    return True


def _settled(conn: sqlite3.Connection, store: Any, held: _Held) -> bool:
    """Whether the held input needs no row: it has one, or the same call landed or was queued since the refusal."""
    from . import write_intake

    if conn.execute("SELECT 1 FROM intake WHERE id = ?", (held.id,)).fetchone() is not None:
        return True
    attempt = held.attempt
    if attempt.write_attempt is not None and conn.execute(
        "SELECT 1 FROM intake INDEXED BY intake_kept_mark WHERE kept_custody = 1 AND scope = ? AND write_attempt = ?",
        (attempt.scope, attempt.write_attempt),
    ).fetchone() is not None:
        return True
    if held.origin is not None and conn.execute(
        f"SELECT 1 FROM intake WHERE origin = ? AND (state IN ('{write_intake.QUEUED}', '{write_intake.APPLYING}') "
        f"OR (state = '{write_intake.APPLIED}' AND finished_at >= ?)) LIMIT 1", (held.origin, held.refused_at),
    ).fetchone() is not None:
        return True
    if held.resend_claim is None:
        return False
    # Raises where the claim cannot be read, so the row stays held for the next pass.
    since, answered = store.landed([held.resend_claim]).get(held.resend_claim, (None, False))
    return since is not None and since >= held.refused_at and (answered or not held.files)


def _place(conn: sqlite3.Connection, held: _Held) -> None:
    """Insert the missed row under its promised id. It joins no open row and it is written past a full cap, with its
    arguments, because a reply said that the input is held."""
    from . import write_intake, write_intake_kept

    attempt = held.attempt
    # A row that holds no files must not take a later attempt that has them, so its digest names the links as sent.
    write_intake_kept.insert_row(
        conn, attempt, held.id, write_intake._json(attempt.arguments),  # noqa: SLF001
        argument_digest=write_intake_kept.digest(attempt.arguments), resend_digest=held.resend_digest,
        now=held.refused_at,
    )


def _delete(store: Any, key: str, seconds: float) -> None:
    with store._connect(timeout=seconds) as conn:  # noqa: SLF001
        conn.execute(f"DELETE FROM mutations WHERE key = ? AND state = '{_STATE}'", (key,))


# --------------------------------------------------------------------------- read


def place(vault_root: Path, intake_ids: Sequence[str], principal: Any, *, dismissing: bool = False) -> None:
    """Move the held inputs that `intake_ids` name into the intake, for the login that holds them only.

    Raises a retryable refusal where the intake cannot take one yet. `dismissing` raises it also while a held row is
    left, which a later sweep would write again. Another login's held input reads as not found, as before the move.
    """
    from . import serving_vault

    root = Path(vault_root)
    if serving_vault.read_only(root):
        return
    for intake_id in intake_ids:
        key, mine = _KEY + intake_id, False
        try:
            store = _store()
            text = _read(store, root, key)
            if text is None:
                continue
            mine = _reaches(principal, text)
            if mine:
                _move(root, store, key, seconds=_MOVE_SECONDS)
            elif dismissing and _has_row(root, intake_id):
                _delete(store, key, _MOVE_SECONDS)  # a move that stopped between its two steps
        except Exception as error:  # noqa: BLE001 - told as busy to the login that holds it, else as not found
            log.warning("a held input could not be placed: %s", type(error).__name__)
            if dismissing or (mine and not _has_row(root, intake_id)):
                raise _not_placed_yet() from error


def place_all(vault_root: Path, principal: Any) -> int:
    """Move every held input of this login before a list; how many are left."""
    from . import serving_vault

    root, left = Path(vault_root), 0
    if serving_vault.read_only(root):
        return 0
    try:
        store = _store()
        for key in _keys(store, root):
            text = _read(store, root, key)
            if text is None or not _reaches(principal, text):
                continue
            try:
                _move(root, store, key, seconds=_MOVE_SECONDS)
            except Exception as error:  # noqa: BLE001 - the list still answers, and counts the input as not placed
                log.warning("a held input could not be placed: %s", type(error).__name__)
                left += 1
                if isinstance(error, TimeoutError | sqlite3.OperationalError):
                    return len(_mine(store, root, principal))  # the next one would wait as long
    except Exception:  # noqa: BLE001 - an unreadable claim store hides no intake row
        log.warning("the held inputs could not be read", exc_info=True)
    return left


def _mine(store: Any, root: Path, principal: Any) -> list[str]:
    texts = ((key, _read(store, root, key)) for key in _keys(store, root))
    return [key for key, text in texts if text is not None and _reaches(principal, text)]


def _store() -> Any:
    from . import writer_lease

    return writer_lease.get_manager().idempotency


def _reaches(principal: Any, text: str) -> bool:
    from . import write_intake, write_intake_access

    row: Mapping[str, Any] = {"principal": json.dumps(json.loads(text)["attempt"]["principal"])}
    return write_intake_access.row_matches(row, write_intake._read_scope(principal))  # noqa: SLF001


def _has_row(root: Path, intake_id: str) -> bool:
    from . import write_intake

    try:
        with write_intake._store(root, mode="read", deadline=time.monotonic() + _MOVE_SECONDS) as conn:  # noqa: SLF001
            return conn.execute("SELECT 1 FROM intake WHERE id = ?", (intake_id,)).fetchone() is not None
    except Exception:  # noqa: BLE001 - unread is not proven
        return False


def _not_placed_yet() -> Exception:
    from .cli_ops import OpError

    lead = "Evermatter received this save's input and has not placed it yet."
    return OpError(
        "MUTATION_BUSY", lead, "Nothing is lost. Send this same request again in a moment.",
        details={"status": "retryable", "committed": False, "retry_after_ms": 1000, "lead": lead},
    )
