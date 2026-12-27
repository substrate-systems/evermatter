"""Saves whose outcome is unknown: the claims that may still settle them, and the rows an earlier release left.

OpenSpec settle-unknown-save-outcomes, decisions 3 and 5. An unknown queued save can still settle through two claims:
the earlier claim that an open receipt settles through (its `replay_key`), and the row's own last replay identity. This
module reads them, on a matching resend and in one bounded sweep step, and settles the row as the replay would have.
A second sweep step classifies the unknown rows that an earlier release left with no `read_first` mark.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from .write_intake import _Claim

log = logging.getLogger(__name__)

#: How a claim of an unknown save stands (`writer_lease.IdempotencyStore.dead_redeem_claim`), reduced to what decides
#: the row: still running, settled one way, or final without an answer.
Stands = Literal["open", "applied", "partial", "uncommitted", "final"]

#: The rows that one sweep step reads, newest first; the claim step and the classification step each take this many.
STEP_ROWS = 64
#: The stored arguments that one classification pass parses at most; it always takes at least one row.
STEP_ARGUMENT_BYTES = 16 * 1024 * 1024
#: The queued unknown rows whose claims no pass has found final yet (decision 5). The first such row creates it.
CLAIM_INDEX = "intake_unknown_claims"


def _replay_column(columns: set[str]) -> str:
    # Only an acknowledgement-pending receipt adds a replay key to the store.
    return "replay_key" if "replay_key" in columns else "NULL AS replay_key"


def claims_of(vault_root: Path, row: Mapping[str, Any], *, deadline: float | None = None) -> tuple[str, ...]:
    """The claims through which an unknown queued row may still settle: its open receipt's, then its own replay's."""
    replay_key = row["replay_key"] if "replay_key" in row.keys() else None  # noqa: SIM118 - sqlite3.Row
    return claim_keys(vault_root, row["id"], row["generation"], json.loads(row["principal"]), replay_key,
                      deadline=deadline)


def claim_keys(vault_root: Path, intake_id: str, generation: int, stored: Mapping[str, Any],
               replay_key: str | None, *, deadline: float | None = None) -> tuple[str, ...]:
    """Resolve the same two identities from a retained row or its in-memory replay."""
    from . import write_intake, writer_lease
    from .governance.principal import request_scope

    principal = write_intake.restore_principal(stored)
    # The writer namespaces a replay key under the saved login, which may differ from the caller checking it.
    with request_scope(principal):
        own = writer_lease.explicit_claim_key(
            vault_root, write_intake.replay_identity(intake_id, generation),
            principal.audience_id, intake_replay=True, deadline=deadline,
        )
    return tuple(dict.fromkeys(key for key in (replay_key, own) if key))


def can_infer_replay_effect(vault_root: Path, claim: _Claim, *, seconds: float) -> bool:
    """Let target evidence settle the replay after checking both of its claims."""
    from .cli_ops import OpError

    deadline = time.monotonic() + seconds
    try:
        keys = claim_keys(vault_root, claim.id, claim.generation, claim.principal, claim.replay_key, deadline=deadline)
        state, _ = stands(vault_root, keys, deadline)
    except (OSError, sqlite3.Error, OpError, KeyError, TypeError, ValueError):
        return False
    return state in ("final", "applied")  # nosemgrep: ep-word-membership -- closed claim proof states


def stands(vault_root: Path, keys: tuple[str, ...], deadline: float | None = None,
           caller: Sequence[str] | None = None) -> tuple[Stands, Any]:
    """How the claims `keys` stand together. An open claim wins: the save may still commit through it.

    A claim whose commit owes its head report counts as open too, so the row is read again and settles once the
    coordinator acknowledges the head. A settled claim answers next. Every other claim, unknown, missing or one whose
    owner lock is provably free, is final: a client call never reuses an intake key, so a final intake claim never
    changes. Without a ``deadline`` a claim that only the store can settle is settled, for the ``caller`` that
    `write_intake_redeem._claim_stands` explains.
    """
    from . import write_intake_redeem
    from .writer_lease import get_manager

    manager = get_manager()
    settled: tuple[Stands, Any] | None = None
    for key in keys:
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            return "open", None
        state, found = write_intake_redeem._claim_stands(  # noqa: SLF001
            vault_root, manager, key, read_timeout=remaining, caller=caller,
        )
        if state in ("open", "owed"):  # nosemgrep: ep-word-membership -- closed `dead_redeem_claim` states
            return "open", None
        if state in ("applied", "partial", "uncommitted") and settled is None:  # nosemgrep: ep-word-membership -- closed `dead_redeem_claim` states
            settled = (state, found)
    return settled or ("final", None)


def install_claim_index(conn: sqlite3.Connection) -> None:
    """Create the claim step's index in the caller's write transaction. A store that has not taken the late columns
    yet gets it from a later row; the caller's own write goes on either way."""
    from . import write_intake_access

    try:
        conn.execute(f"CREATE INDEX IF NOT EXISTS {CLAIM_INDEX} ON intake(seq) "
                     f"WHERE {write_intake_access.unresolved_effect_sql()} AND kept_custody = 0 "
                     "AND claim_read_at IS NULL")
    except sqlite3.OperationalError:
        log.debug("the unknown-claim index waits for the store's late columns", exc_info=True)


def settle(vault_root: Path, intake_id: str, generation: int, state: Stands, found: Any, *,
           deadline: float | None = None, by_target: bool = False) -> bool:
    """Settle one unknown queued row by its claim, under a conditional write on its state and generation.

    "applied" ends it applied, "partial" ends it `SAVE_INCOMPLETE` naming what the claim left out, "uncommitted" ends
    it failed with nothing committed, and "final" records `claim_read_at` so that no pass reads the claims again. An
    "open" claim leaves the row. Returns whether the row changed.
    """
    from . import write_intake, write_intake_access, write_intake_kept, write_intake_redeem
    from .mutation_terminal import whole_landing

    if state == "open":
        return False
    now = time.time()
    unresolved = write_intake_access.unresolved_effect_sql()
    with write_intake._write(vault_root, deadline=deadline, work_deadline=deadline) as conn:  # noqa: SLF001
        write_intake_kept._add_late_columns(conn)  # noqa: SLF001 - a foreground retry can reach a store before startup migration
        install_claim_index(conn)
        if state == "final":
            return conn.execute(
                f"UPDATE intake SET claim_read_at = ? WHERE id = ? AND generation = ? AND {unresolved}",
                (now, intake_id, generation),
            ).rowcount == 1
        if state == "applied":
            files, custody = write_intake_kept.landing_requirements(conn, intake_id)
            if not whole_landing(custody, found, committed=True, files=files, full_reply=True):
                state = "partial"
        if state == "applied":
            outcome = {"inferred" if by_target else "settled_by_claim": True, "committed": True}
            if isinstance(found, Mapping):
                outcome = {**write_intake._bounded_outcome(found), **outcome}  # noqa: SLF001
            # A later edit can mark the save read-first while the target proof runs.
            guard = "AND claim_read_at IS NOT NULL AND read_first IS NULL" if by_target else ""
            changed = conn.execute(
                "UPDATE intake SET state = ?, arguments = NULL, error_code = NULL, outcome = ?, updated_at = ?, "
                f"finished_at = ? WHERE id = ? AND generation = ? AND {unresolved} {guard} "
                "RETURNING origin, origin_ttl",
                (write_intake.APPLIED, write_intake._report_json(outcome), now, now, intake_id,  # noqa: SLF001
                 generation),
            ).fetchone()
        else:
            incomplete = (write_intake_redeem.incomplete_save(_arguments(conn, intake_id), found)
                          if state == "partial" and isinstance(found, Mapping) else None)
            if state == "partial":
                # The replay's own refusal for a save that left parts out (`write_intake._incomplete_save`).
                error = dict(incomplete) if incomplete is not None else write_intake_redeem.lost_reply()
                code = write_intake.INCOMPLETE_SAVE
            else:
                error = dict(found) if isinstance(found, Mapping) else {
                    "code": "SAVE_NOT_APPLIED", "message": "the save wrote nothing", "committed": False}
                code = str(error.get("code") or "SAVE_NOT_APPLIED")
            changed = conn.execute(
                "UPDATE intake SET error_code = ?, error = ?, commit_reached = ?, updated_at = ?, finished_at = ? "
                f"WHERE id = ? AND generation = ? AND {unresolved} RETURNING origin, origin_ttl",
                # The claim states the whole effect, as `effect_proved` does at the replay's own finish.
                (code, write_intake._report_json(error), 0, now, now, intake_id, generation),  # noqa: SLF001
            ).fetchone()
    if changed is None:
        return False
    # The settled row now answers its origin for the normal retry window, as the replay's own finish does.
    origin, ttl = changed
    expires_at = now + ttl if ttl is not None else None
    state_now = write_intake.APPLIED if state == "applied" else write_intake.FAILED
    write_intake._note_finished(vault_root, origin, intake_id, expires_at, state=state_now)  # noqa: SLF001
    write_intake._note_failed(vault_root)  # noqa: SLF001 - the reply's block reads the row again
    return True


def end_kept(vault_root: Path, claim: str, *, since: float, saved: bool, answer: Mapping[str, Any] | None) -> None:
    """End the kept row of an unknown save whose `claim` the store has decided; a row that ended stays as it is.

    `since` is when the claim's attempt was last written. An earlier attempt of the claim may have a row of its own,
    which this answer says nothing about, so a row from before it stays unknown.

    It runs before the claim ends. A process that stops between the two leaves the claim open, so the next pass asks
    the store again, hears the same, and finds the row ended.
    """
    from . import write_intake, write_intake_access, write_intake_kept, write_intake_settle

    deadline = time.monotonic() + write_intake._STORE_TIMEOUT_SECONDS  # noqa: SLF001
    try:
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            rows = conn.execute(
                "SELECT id, generation FROM intake INDEXED BY intake_claim_key WHERE claim_key = ? "
                f"AND {write_intake_access.unresolved_effect_sql()} AND updated_at >= ?", (claim, since)).fetchall()
            if write_intake_kept.unknown_redeems_indexed(conn):
                rows += conn.execute(
                    f"SELECT id, generation FROM intake INDEXED BY {write_intake_kept.UNKNOWN_REDEEM_INDEX} "
                    f"WHERE {write_intake_kept.unknown_redeem_sql()} AND redeem_key = ? AND updated_at >= ?",
                    (claim, since)).fetchall()
    except FileNotFoundError:
        return  # nothing was ever kept here
    not_saved = {"code": write_intake_settle.NOT_LANDED_CODE, "message": "Nothing was saved.",
                 "remediation": "Send the save again.", "committed": False}
    for intake_id, generation in rows:
        settle(vault_root, intake_id, generation, "applied" if saved else "uncommitted", answer if saved else not_saved)


def end_cancelled(vault_root: Path, claim: str, since: float | None) -> None:
    """`end_kept` for a call that found its own save cancelled and runs now. It never keeps that call from running."""
    if since is None:
        return
    try:
        end_kept(vault_root, claim, since=since, saved=False, answer=None)
    except (OSError, sqlite3.Error, TimeoutError, RuntimeError):
        log.warning("the row of a cancelled save could not be ended", exc_info=True)


def stored_leaf(command: str, arguments: str | None, form: str | None, surface: str | None) -> dict[str, Any] | None:
    """The grouped command's fields of a stored call, or None where they cannot be read."""
    from . import write_intake_kept

    if arguments is None:
        return None
    try:
        stored = json.loads(arguments)
        tool = (json.loads(surface) or {}).get("tool") if surface else None
    except (ValueError, AttributeError):
        return None
    if not isinstance(stored, dict):
        return None
    if form != "wire":
        return stored
    return write_intake_kept._leaf_of(command, stored, "wire", tool)  # noqa: SLF001


def earlier_read_first(command: str, leaf: Mapping[str, Any] | None) -> bool:
    """An unknown save that an earlier release left: every update is read-first, because that release marked no
    later save of its target (decision 3). A save whose call cannot be read counts as read-first."""
    from . import write_intake
    from .commands import save_custody

    named = write_intake.command_named(command)
    try:
        custody = None if named is None or leaf is None else save_custody(named, leaf)
    except Exception:  # noqa: BLE001 - an unreadable call is classified the safe way
        custody = None
    # `effect` is `operation_entries.EffectKind`, a closed registry value.
    return custody is None or custody.effect == "update"


def classify(conn: sqlite3.Connection, row: Mapping[str, Any], now: float) -> bool:
    """Store the read-first mark of an unmarked unknown row, in the caller's write transaction; return it.

    One parse of its stored arguments, on this path only. A row that another writer marked keeps that mark.
    """
    leaf = stored_leaf(row["command"], row["arguments"], row["argument_form"], row["surface"])
    read_first = earlier_read_first(row["command"], leaf)
    conn.execute("UPDATE intake SET read_first = ?, read_first_at = CASE WHEN ? THEN ? ELSE read_first_at END "
                 "WHERE id = ? AND read_first IS NULL", (int(read_first), read_first, now, row["id"]))
    marked = conn.execute("SELECT read_first, read_first_at FROM intake WHERE id = ?", (row["id"],)).fetchone()
    return bool(marked is not None and marked[0])


def _arguments(conn: sqlite3.Connection, intake_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT arguments FROM intake WHERE id = ?", (intake_id,)).fetchone()
    try:
        stored = json.loads(row[0]) if row is not None and row[0] else {}
    except ValueError:
        return {}
    return stored if isinstance(stored, dict) else {}


#: The read budget of one target check that settles an unknown save, in the drainer or the sweep.
_CHECK_SECONDS = 2.0


def target_matches(vault_root: Path, command: str, leaf: Mapping[str, Any] | None,
                   principal: Mapping[str, Any]) -> bool:
    """Whether the target of an unknown queued save holds what it sent, read as its own login reads it, within a
    bounded read budget (decision 5). Never raises: an unreadable target leaves the outcome unknown."""
    from . import request_budget, write_intake, write_intake_target
    from .commands import save_custody
    from .governance.principal import request_scope

    named = write_intake.command_named(command)
    if named is None or leaf is None:
        return False
    check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=_CHECK_SECONDS), bound_store_reads=True,
                                         parent=request_budget.current_checkpoint())
    try:
        custody = save_custody(named, leaf)
        if custody is None:
            return False
        with request_scope(write_intake.restore_principal(principal)), request_budget.checking(check):
            return write_intake_target.check(vault_root, custody, leaf) == "match"
    except request_budget.ReadBudgetExhausted:
        return False
    except Exception:  # noqa: BLE001 - an unreadable target leaves the outcome for the owner
        log.debug("an unknown queued save's target could not be checked", exc_info=True)
        return False


def settle_by_claims(vault_root: Path, row: Mapping[str, Any], *, deadline: float | None = None) -> Stands:
    """Read the claims of one unknown queued row and settle it by them, as a resend that meets it does."""
    from . import request_budget
    from .cli_ops import OpError

    try:
        caller = (row["command"], row["principal"]) if deadline is None else None
        state, found = stands(vault_root, claims_of(vault_root, row, deadline=deadline), deadline, caller)
        if deadline is not None and time.monotonic() >= deadline:
            return "open"
        if state != "open":
            settle(vault_root, row["id"], row["generation"], state, found, deadline=deadline)
    except (OSError, sqlite3.Error, OpError, TimeoutError, request_budget.ReadBudgetExhausted):
        if deadline is None:
            raise
        # A foreground deadline cannot prove that the earlier claim stopped writing.
        return "open"
    return state


#: Where the next claim step of a vault continues below the newest rows, so rows whose claims stay open, such as a
#: commit that owes its head report, never starve older ones; as the redeem sweep's `_UNKNOWN_AFTER`.
_CLAIMS_BEFORE: dict[Path, int] = {}


def sweep_claims(vault_root: Path) -> int:
    """One bounded step: the unknown queued rows whose claims may still settle them, newest first; the number settled.

    A full step leaves a cursor, so the next one reads the rows below it, and the step after the oldest starts at the
    newest again. Never raises: a step that fails leaves its rows for the next pass.
    """
    from . import write_intake

    before = _CLAIMS_BEFORE.get(vault_root)
    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                            (CLAIM_INDEX,)).fetchone() is None:
                return 0  # the first unknown queued row creates it (`install_claim_index`)
            present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
            replay = _replay_column(present)
            below = "" if before is None else " AND seq < ?"
            rows = conn.execute(
                f"SELECT seq, id, generation, command, principal, {replay} FROM intake INDEXED BY {CLAIM_INDEX} "
                f"WHERE {_claim_set_sql()}{below} ORDER BY seq DESC LIMIT ?",
                (STEP_ROWS,) if before is None else (before, STEP_ROWS),
            ).fetchall()
    except FileNotFoundError:
        return 0
    except Exception:  # noqa: BLE001 - the next pass reads them again
        log.warning("the unknown-claim step could not read its rows", exc_info=True)
        return 0
    _CLAIMS_BEFORE[vault_root] = rows[-1]["seq"] if len(rows) == STEP_ROWS else None
    settled = 0
    for row in rows:
        try:
            settled += settle_by_claims(vault_root, row) not in ("open", "final")  # nosemgrep: ep-word-membership -- closed `Stands` values
        except Exception:  # noqa: BLE001 - one row's failure leaves it for the next pass
            log.warning("an unknown queued save's claims could not be read: intake %s", row["id"], exc_info=True)
    return settled


def _claim_set_sql() -> str:
    from . import write_intake_access

    return f"{write_intake_access.unresolved_effect_sql()} AND kept_custody = 0 AND claim_read_at IS NULL"


def sweep_unclassified(vault_root: Path) -> int:
    """One bounded step over unknown rows, queued or kept, that an earlier release left without a read-first mark.

    Each row is classified from its stored call, every update read-first from now (decision 3). A queued row that holds
    its arguments also takes its call digest and target key, and one target check: a match ends it applied, inferred.
    A step stops at `STEP_ROWS` rows or `STEP_ARGUMENT_BYTES` of stored arguments, and takes at least one row. Returns
    the rows it ended, as the sweep counts the saves it settled; a mark alone settles nothing. Never raises.
    """
    from . import write_intake, write_intake_kept

    rows: list[sqlite3.Row] = []
    try:
        with write_intake._store(vault_root, mode="read") as conn:  # noqa: SLF001
            if conn.execute("SELECT 1 FROM sqlite_schema WHERE type = 'index' AND name = ?",
                            (write_intake_kept.UNCLASSIFIED_INDEX,)).fetchone() is None:
                return 0
            size = 0
            replay = _replay_column({column[1] for column in conn.execute("PRAGMA table_info(intake)")})
            # Row by row: the cursor parses no row past the byte bound.
            for row in conn.execute(
                "SELECT id, generation, command, arguments, argument_form, surface, principal, "
                f"kept_custody, {replay}, claim_read_at, "
                "COALESCE(length(CAST(arguments AS BLOB)), 0) AS argument_bytes "
                f"FROM intake INDEXED BY {write_intake_kept.UNCLASSIFIED_INDEX} "
                f"WHERE {_unclassified_sql()} ORDER BY seq DESC LIMIT ?", (STEP_ROWS,),
            ):
                size += row["argument_bytes"]
                if rows and size > STEP_ARGUMENT_BYTES:
                    break
                rows.append(row)
    except FileNotFoundError:
        return 0
    except Exception:  # noqa: BLE001 - the next pass reads them again
        log.warning("the unclassified-save step could not read its rows", exc_info=True)
        return 0
    ended = 0
    for row in rows:
        try:
            ended += _classify_swept(vault_root, row)
        except Exception:  # noqa: BLE001 - one row's failure leaves it for the next pass
            log.warning("an earlier-release unknown save could not be classified: intake %s", row["id"],
                        exc_info=True)
    return ended


def _unclassified_sql() -> str:
    from . import write_intake_access

    return f"{write_intake_access.unresolved_effect_sql()} AND read_first IS NULL"


def _classify_swept(vault_root: Path, row: sqlite3.Row, *, deadline: float | None = None) -> bool:
    """Classify one unmarked row, or end it applied when its target holds what it sent; whether it ended."""
    from . import write_intake, write_intake_kept

    leaf = stored_leaf(row["command"], row["arguments"], row["argument_form"], row["surface"])
    queued = not row["kept_custody"] and leaf is not None
    principal: dict[str, Any] = {}
    if queued:
        try:
            principal = json.loads(row["principal"]) or {}
        except (TypeError, ValueError):
            queued = False
    if queued:
        if row["claim_read_at"] is None:
            claim_state = settle_by_claims(vault_root, row, deadline=deadline)
            if claim_state != "final":
                return claim_state != "open"
        if target_matches(vault_root, row["command"], leaf, principal):
            return settle(vault_root, row["id"], row["generation"], "applied", None,
                          deadline=deadline, by_target=True)
    target = (write_intake_kept.failure_target(vault_root, row["command"], leaf, principal)
              if queued and leaf is not None else None)
    now = time.time()
    with write_intake._write(vault_root, deadline=deadline, work_deadline=deadline) as conn:  # noqa: SLF001
        current = read_unknown_row(conn, row["id"])
        if current is None or current["generation"] != row["generation"] or current["read_first_mark"] is not None:
            return False
        classify(conn, row, now)
        if queued and leaf is not None:
            install_claim_index(conn)
            write_intake_kept.record_call(conn, leaf, row["id"])
            if target is not None:
                write_intake_kept.record_failure_target(conn, row["id"], row["generation"], target)
    write_intake._note_failed(vault_root)  # noqa: SLF001 - the reply's block reads the row again
    return False


#: What an unknown queued row does to its identical call (`hold_of`); None runs the call.
Held = Literal["read_first", "open", "settled"]


def hold_of(vault_root: Path, intake_id: str, *, window: float, now: float, read_claims: bool = True) -> Held | None:
    """Whether the unknown row `intake_id` holds its identical call (decisions 1, 3 and 5).

    "read_first" within the call's retry window from its mark, "open" while a claim of it may still commit, and
    "settled" when its claim settled it just now, so the caller answers from the row again. An unclassified row,
    which an earlier release left, is classified first, once. Reads the stored call only for that.
    """
    from . import write_intake

    deadline = time.monotonic() + write_intake._RECEIPT_SNAPSHOT_SECONDS  # noqa: SLF001
    with write_intake._bounded_receipt_snapshot(vault_root) as conn:  # noqa: SLF001
        row = read_unknown_row(conn, intake_id)
    if row is None:
        return None
    if read_claims and not row["kept_custody"] and row["claim_read_at"] is None:
        state = settle_by_claims(vault_root, row, deadline=deadline)
        if state == "open":
            return "open"
        if state != "final":
            return "settled"
    if row["read_first_mark"] is None:
        return _classify_met(vault_root, row, now=now, window=window, deadline=deadline)
    if row["read_first"] and row["read_first_at"] is not None and row["read_first_at"] + window > now:
        return "read_first"
    return None


def read_unknown_row(conn: sqlite3.Connection, intake_id: str) -> sqlite3.Row | None:
    """Read the unresolved row's claim binding, including rows from before the later columns."""
    from . import write_intake_access, write_intake_kept

    unresolved = write_intake_access.unresolved_effect_sql()
    columns = write_intake_kept.unknown_columns(conn)
    present = {row[1] for row in conn.execute("PRAGMA table_info(intake)")}
    kept = "kept_custody" if "kept_custody" in present else "0 AS kept_custody"
    replay = _replay_column(present)
    return conn.execute(f"SELECT id, generation, principal, {columns}{kept}, {replay} FROM intake "
                        f"WHERE id = ? AND {unresolved}", (intake_id,)).fetchone()


def _classify_met(vault_root: Path, receipt: sqlite3.Row, *, now: float, window: float, deadline: float) -> Held | None:
    """Use the sweep's backfill before a foreground retry can retire an earlier row's classification."""
    from . import request_budget, write_intake, write_intake_access, write_intake_kept
    from .cli_ops import OpError

    intake_id = receipt["id"]
    try:
        # A retry can meet this row before the startup pass adds the late columns.
        with write_intake_kept._transaction(vault_root, deadline, prepare=True) as conn:  # noqa: SLF001
            replay = _replay_column({column[1] for column in conn.execute("PRAGMA table_info(intake)")})
            row = conn.execute("SELECT id, generation, command, arguments, argument_form, surface, principal, "
                               f"kept_custody, {replay}, claim_read_at FROM intake WHERE id = ? AND generation = ? AND "
                               f"{write_intake_access.unresolved_effect_sql()} AND read_first IS NULL",
                               (intake_id, receipt["generation"])).fetchone()
        if row is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "open"
            checkpoint = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=remaining),
                                                       bound_store_reads=True)
            with request_budget.checking(checkpoint):
                if _classify_swept(vault_root, row, deadline=deadline):
                    return "settled"
        with write_intake._bounded_receipt_snapshot(vault_root, seconds=deadline - time.monotonic()) as conn:  # noqa: SLF001
            current = read_unknown_row(conn, intake_id)
    except (OSError, sqlite3.Error, OpError, TimeoutError, request_budget.ReadBudgetExhausted):
        return "open"
    if current is None or current["generation"] != receipt["generation"]:
        return "settled"
    if current["read_first_mark"] is None:
        return "open"
    if current["read_first"] and current["read_first_at"] is not None and current["read_first_at"] + window > now:
        return "read_first"
    return None
