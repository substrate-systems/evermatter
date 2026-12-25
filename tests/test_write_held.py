"""A refused save whose `kept` write missed its bound is held in the claim store, and a sweep then keeps it.

Each test holds the intake's write lock from a second connection for as long as it needs, so a miss is forced and never
left to the clock (OpenSpec keep-every-write-attempt, decision 20).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from textwrap import dedent

import pytest
import test_collection_store_service
import test_write_intake
import test_write_intake_files
from test_collection_store_service import CID
from test_write_intake import (
    _Hold,
    _pages_titled,
    _remember_kwargs,
    _send,
    _wait_for_state,
)
from test_write_intake_files import _PHOTO, _evidence, _held_photo, _local_session
from test_write_no_loss import (
    _command,
    _mcp,
    _mcp_call,
    _misses,
    _owner_attempt,
    _refused_note,
    _store_held_for,
)
from test_write_no_loss_late import _APPEND, _leave_then_end

from evermatter import (
    agent_refusal,
    cli_ops,
    write_intake,
    write_intake_held,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

drainer = test_write_intake.drainer
managers = test_write_intake.managers
_short_intake_wait = test_write_intake._short_intake_wait  # noqa: SLF001
service = test_collection_store_service.service
_LONG = 60  # seconds that a held store outlasts any bound


@contextmanager
def _stuck(vault: Path, monkeypatch):
    """The intake stays locked past the bound of a kept write until the body ends."""
    with write_intake._write(vault, create=True):  # noqa: SLF001 - give the peer an existing store to lock
        pass
    with monkeypatch.context() as patch:
        patch.setattr(write_intake_kept, "REFUSED_BOUND_SECONDS", 0.2)
        patch.setattr(write_intake_kept, "WRITE_BOUND_SECONDS", 0.5)
        with _store_held_for(vault, _LONG):
            yield


@contextmanager
def _missing(monkeypatch):
    """Every kept write misses at once, so a test of the held rows alone waits for no lock."""
    def miss(_root, attempt, **_kwargs):
        return write_intake_kept.Keeping(None, not_kept="unavailable", missed=replace(attempt, target=("", "")))

    with monkeypatch.context() as patch:
        patch.setattr(write_intake_kept, "keep_with_files", miss)
        yield


def _hold(vault: Path, monkeypatch, attempt, **kwargs) -> write_intake_kept.Keeping:
    with _missing(monkeypatch):
        return write_intake_held.keep(vault, attempt, resend_claim=None, **kwargs)


def _held() -> list[dict]:
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        return [json.loads(row[0]) for row in conn.execute(
            "SELECT arguments FROM mutations WHERE state = 'held' ORDER BY updated_at")]


def _rows(vault: Path) -> list[dict]:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT id, state, arguments, outcome, accepted_at, write_attempt, command FROM intake ORDER BY seq")]


def _refused(command: str, vault: Path, sent: dict, **kwargs) -> Exception:
    with pytest.raises(Exception) as raised:  # noqa: PT011 - each leaf refuses with its own type
        _send(_command(command), vault, sent, **kwargs)
    return raised.value


def _id(error: Exception) -> str:
    return error.kept["ref"].removeprefix(write_intake.REF_PREFIX)


# --------------------------------------------------------------------------- 8b.2 the hold


def test_a_refused_save_whose_kept_write_missed_is_received_and_later_reads_as_kept(vault, monkeypatch) -> None:
    """Defect: the reply said that the input was not kept, and the text of the note lived only in the agent's context."""
    mcp = _mcp(monkeypatch)
    before = _misses("unavailable")
    sent = {"title": "Field notes", "type": "no-such-type", "content": "# Field notes\n\nThe north meadow floods."}
    with _stuck(vault, monkeypatch):
        error = _mcp_call(mcp, "create_note", sent)["error"]

    assert error["message"].startswith("Not saved: ")
    assert write_intake_kept.INPUT_RECEIVED in error["message"]
    assert error["kept"]["ref"] not in error["message"]
    assert error["diagnostics"]["kept_state"] == "held"
    assert _misses("unavailable") == before, "a held input is no lost input"
    ref = error["kept"]["ref"]
    assert error["kept"]["redeem"]["arguments"]["arguments"] == {"ref": ref}

    read = _send(_command("review_memory"), vault, {"mode": "queued-write", "ref": ref})["queued_write"]

    assert read["state"] == "kept" and "The north meadow floods." in json.dumps(read["arguments"]), read
    assert _held() == []


def test_a_wire_refusal_is_held_as_sent_and_the_sweep_keeps_it(vault, monkeypatch) -> None:
    """No claim exists for a call that its tool's schema refuses."""
    sent = {"collection": "Planning/Roadmap", "item": "Ship the beta", "why": "agreed at the planning review"}
    mcp = _mcp(monkeypatch)
    with _stuck(vault, monkeypatch):
        error = _mcp_call(mcp, "add_plan_item", sent)["error"]
    assert error["diagnostics"]["kept_state"] == "held", error
    refused_at = _held()[0]["refused_at"]

    write_intake_sweep.sweep(vault)

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["arguments"]), row["accepted_at"]) == ("kept", sent, refused_at)
    assert write_intake.ref_for(row["id"]) == error["kept"]["ref"]


@pytest.mark.parametrize("scope", ["principal:session-a", None], ids=["keyed", "unkeyed"])
def test_a_save_with_and_without_a_claim_is_held(vault, monkeypatch, scope) -> None:
    with _stuck(vault, monkeypatch):
        error = _refused("remember", vault, _refused_note(), scope=scope)
    assert error.kept_diagnostics["kept_state"] == "held"
    write_intake_sweep.sweep(vault)
    (row,) = _rows(vault)
    assert (row["id"], row["state"]) == (_id(error), "kept")
    assert json.loads(row["arguments"])["content"] == _refused_note()["content"]


def test_a_refusal_of_a_changed_record_snapshot_is_held_with_the_version_it_read(vault, monkeypatch) -> None:
    """The guard is read before the write that misses, so a later redeem compares with what the edit was kept against."""
    collection = test_write_intake._ledger_declaring_a_status(vault)  # noqa: SLF001
    guards, _row_id = test_write_intake._record_a_draft_entry(vault, collection)  # noqa: SLF001
    stale = {**guards, "expected_item_hash": "0" * 64}
    call = test_write_intake._status_call(collection, "update", "published", **stale)  # noqa: SLF001
    with _stuck(vault, monkeypatch):
        error = _refused("record_memory", vault, call)
    assert error.kept_diagnostics["kept_state"] == "held"
    (held,) = _held()
    assert held["attempt"]["target"][0]
    write_intake_sweep.sweep(vault)
    (row,) = _rows(vault)
    assert row["state"] == "kept" and json.loads(row["arguments"])["changes"] == {"status": "published"}


def test_a_held_busy_answer_whose_same_call_lands_lists_no_failed_save(vault, managers, monkeypatch) -> None:
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
    sent = _remember_kwargs(vault, 61)
    with _Hold(holder, vault), _stuck(vault, monkeypatch):
        error = _refused("remember", vault, sent)
    assert "Your input was received and is not placed yet." in error.kept_fate
    assert len(_held()) == 1

    _send(_command("remember"), vault, sent)
    write_intake_sweep.sweep(vault)

    assert _held() == [] and _rows(vault) == []
    assert len(_pages_titled(vault, "Queued save 61")) == 1


def test_a_held_busy_answer_whose_same_call_was_queued_is_dropped(vault, managers, drainer, monkeypatch) -> None:
    """The queue holds the call under its own origin, so the held copy adds nothing, before and after it lands."""
    _writer, holder = managers
    sent = _remember_kwargs(vault, 62)
    with _Hold(holder, vault):
        with monkeypatch.context() as patch:
            patch.setenv("EVERMATTER_BUSY_INTAKE", "0")
            patch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")
            with _stuck(vault, monkeypatch):
                _refused("remember", vault, sent)
        (held,) = _held()
        assert held["origin"]
        queued = _send(_command("remember"), vault, sent)["queued_write"]["ref"]
        write_intake_held.sweep(vault, writer_lease.get_manager().idempotency)
        assert _held() == []
        assert [write_intake.ref_for(row["id"]) for row in _rows(vault)] == [queued]
    _wait_for_state(vault, queued, "applied")
    assert len(_pages_titled(vault, "Queued save 62")) == 1


def test_a_corrected_call_reuses_the_key_of_a_held_input(vault, monkeypatch) -> None:
    """The held row takes a key of its own, so the caller's key stays free for the corrected call."""
    with _stuck(vault, monkeypatch):
        error = _refused("remember", vault, {**_refused_note(), "idempotency_key": "field-notes"})
    assert error.kept_diagnostics["kept_state"] == "held"

    _send(_command("remember"), vault, {**_remember_kwargs(vault, 63), "idempotency_key": "field-notes"})
    write_intake_sweep.sweep(vault)

    assert len(_pages_titled(vault, "Queued save 63")) == 1
    assert [row["id"] for row in _rows(vault) if row["state"] == "kept"] == [_id(error)]


def test_a_held_save_with_files_says_that_they_must_be_sent_again(vault, managers, monkeypatch) -> None:
    _writer, holder = managers
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
    with _local_session("session-a"):
        handle = _held_photo(vault)["file"]
        with _Hold(holder, vault), _stuck(vault, monkeypatch), pytest.raises(OpError) as busy:
            _evidence(vault, handle)
        assert busy.value.kept_diagnostics["kept_state"] == "held"
        assert "Its files are not held, so a new send must include them again." in busy.value.kept_fate
        write_intake_sweep.sweep(vault)
        (row,) = _rows(vault)
        assert row["state"] == "kept"
        assert test_write_intake_files._pinned_files(vault) == []  # noqa: SLF001
        saved = _evidence(vault, handle)
    assert (vault / saved["files"][0]["stored_path"]).read_bytes() == _PHOTO


def test_an_unknown_outcome_stays_unknown_while_it_is_held_and_after(vault, monkeypatch) -> None:
    calls = []

    def broken(*_args, **_kwargs):
        calls.append(1)
        writer_lease.validate_active_write_fence()
        raise OSError("the disk returned an error")

    sent = _remember_kwargs(vault, 64)
    with _stuck(vault, monkeypatch), pytest.raises(OpError) as raised:
        _send(replace(_command("remember"), leaf=broken), vault, sent)
    error = raised.value
    reply = agent_refusal.reply(
        cli_ops.public_refusal(error), error, command="remember", called=sent, parameters=(), write=True, full=False,
        envelope={})["error"]
    assert reply["message"].startswith("Not confirmed: "), reply["message"]
    assert write_intake_kept.INPUT_RECEIVED_UNKNOWN in reply["message"]
    assert reply["diagnostics"]["kept_state"] == "held" and "redeem" not in reply["kept"]

    write_intake_sweep.sweep(vault)

    (row,) = _rows(vault)
    assert (row["id"], row["state"], json.loads(row["outcome"])) == (_id(error), "failed", {"outcome_unknown": True})
    assert json.loads(row["arguments"])["title"] == "Queued save 64"
    refused = _refused("triage_memory", vault, {"ref": error.kept["ref"], "action": "redeem-save"})
    assert refused.code == "KEPT_SAVE_NEEDS_OWNER", refused
    assert calls == [1]


def test_a_late_refusal_that_both_writers_see_is_held_once(service, monkeypatch) -> None:
    """The claim site and the completion hook share the attempt's id, so one attempt never has two rows."""
    keep, seen, done = writer_lease.keep_abandoned_request, [], threading.Event()

    def then_tell(attempt, error):
        keep(attempt, error)
        seen.append(attempt)
        done.set()

    monkeypatch.setattr(writer_lease, "keep_abandoned_request", then_tell)
    with _stuck(service.root, monkeypatch):
        _leave_then_end(service, monkeypatch, "refused", idempotency_key="late-and-held", **_APPEND)
        assert done.wait(20)
        assert len(_held()) == 1 and _held()[0]["attempt"]["told"] is False
    # The other writer comes once the intake is free, and writes its row before any sweep.
    keep(seen[0], OpError("INVALID_ARGUMENT", "the late refusal comes before any commit"))
    write_intake_held.sweep(service.root, service.manager.idempotency)

    assert _held() == []
    (row,) = [row for row in _rows(service.root) if row["command"] == "record_memory"]
    assert row["state"] == "kept" and json.loads(row["arguments"])["collection"] == CID


def test_the_store_holds_at_most_its_limit_and_past_it_a_miss_is_counted(vault, monkeypatch) -> None:
    before = _misses("unavailable")
    for number in range(write_intake_held.LIMIT):
        assert _hold(vault, monkeypatch, _owner_attempt(title=f"Note {number}")).held
    past = _hold(vault, monkeypatch, _owner_attempt(title="One too many"))
    assert write_intake_held.LIMIT == 64
    assert (past.held, past.not_kept, past.intake_id) == (False, "unavailable", None)
    assert _misses("unavailable") == before + 1 and len(_held()) == 64


# --------------------------------------------------------------------------- 8b.3 the move


def test_a_move_whose_process_died_before_it_let_go_gives_one_row(vault, monkeypatch) -> None:
    """The child commits the intake row and dies before it deletes the held one; the next sweep finds the promised id."""
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    died = subprocess.run(
        [sys.executable, "-c", dedent("""
            import os, sys
            from pathlib import Path
            from evermatter import write_intake_held, writer_lease
            write_intake_held._delete = lambda *_: os._exit(70)
            write_intake_held.sweep(Path(sys.argv[1]), writer_lease.get_manager().idempotency)
        """), str(vault)], capture_output=True, text=True, check=False, timeout=120,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")})
    assert died.returncode == 70, died.stdout + died.stderr
    assert len(_held()) == 1 and [row["id"] for row in _rows(vault)] == [held.intake_id]

    write_intake_sweep.sweep(vault)

    assert _held() == [] and [row["id"] for row in _rows(vault)] == [held.intake_id]


def test_a_held_input_is_kept_in_full_past_a_full_cap(vault, monkeypatch) -> None:
    """Its reply said that the input is held, so the cap that refuses a new row does not drop it."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    assert write_intake_kept.keep(vault, _owner_attempt(title="First")).intake_id
    unknown = replace(_owner_attempt(title="Third"), state="failed", ending=True, outcome={"outcome_unknown": True},
                      error_code="MUTATION_OUTCOME_UNKNOWN")
    held = [_hold(vault, monkeypatch, _owner_attempt(title="Second")), _hold(vault, monkeypatch, unknown)]

    write_intake_sweep.sweep(vault)

    rows = {row["id"]: row for row in _rows(vault)}
    assert [json.loads(rows[keeping.intake_id]["arguments"])["title"] for keeping in held] == ["Second", "Third"]
    assert write_intake_kept.keep(vault, _owner_attempt(title="Fourth")).not_kept, "a swept row counts in the cap"


def test_two_held_rows_of_the_same_call_both_keep_the_id_that_a_reply_named(vault, monkeypatch) -> None:
    ids = [_hold(vault, monkeypatch, _owner_attempt(title="Field notes")).intake_id for _ in range(2)]
    write_intake_sweep.sweep(vault)
    assert [row["id"] for row in _rows(vault)] == ids
    for intake_id in ids:
        assert write_intake.read(vault, ref=write_intake.ref_for(intake_id))["queued_write"]["state"] == "kept"


@contextmanager
def _slow_mover(vault: Path, monkeypatch):
    """A mover in another thread that has read the held row, and takes the intake's lock only once the body ends."""
    paused, resume, outcome = threading.Event(), threading.Event(), []
    transaction = write_intake_kept._transaction  # noqa: SLF001

    def waiting(*args, **kwargs):
        if threading.current_thread() is mover:
            paused.set()
            assert resume.wait(20)
        return transaction(*args, **kwargs)

    mover = threading.Thread(target=lambda: outcome.append(
        write_intake_held.sweep(vault, writer_lease.get_manager().idempotency)))
    monkeypatch.setattr(write_intake_kept, "_transaction", waiting)
    mover.start()
    try:
        assert paused.wait(20)
        yield
    finally:
        resume.set()
        mover.join(20)
    assert outcome == [0], "the slow mover found nothing left to move"


def test_two_movers_at_once_give_one_row(vault, monkeypatch) -> None:
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    with _slow_mover(vault, monkeypatch):
        assert write_intake_held.sweep(vault, writer_lease.get_manager().idempotency) == 1
    assert [row["id"] for row in _rows(vault)] == [held.intake_id]


def test_a_slow_mover_does_not_bring_back_a_row_that_was_dismissed(vault, monkeypatch) -> None:
    """The mover holds a copy of the input. A dismissal in between ends the row, and the mover must look again."""
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    with _slow_mover(vault, monkeypatch):
        write_intake.dismiss(vault, write_intake.ref_for(held.intake_id))
    assert _held() == []
    assert not [row for row in _rows(vault) if row["state"] == "kept"]


def test_a_dismissal_completes_only_once_the_held_row_is_gone(vault, monkeypatch) -> None:
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    ref = write_intake.ref_for(held.intake_id)

    def locked(*_args):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(write_intake_held, "_delete", locked)
        with pytest.raises(OpError) as busy:
            write_intake.dismiss(vault, ref)
    assert (busy.value.code, busy.value.details["committed"]) == ("MUTATION_BUSY", False)
    assert [row["state"] for row in _rows(vault)] == ["kept"], "nothing was dismissed"

    write_intake.dismiss(vault, ref)
    write_intake_sweep.sweep(vault)
    assert _held() == [] and not [row for row in _rows(vault) if row["state"] == "kept"]


def test_a_held_row_adds_nothing_to_the_schema_and_no_other_pass_touches_it(vault, monkeypatch) -> None:
    """An earlier release opens the file as before: it reads the states that it names, and `held` is none of them."""
    store = writer_lease.get_manager().idempotency

    def schema() -> list[tuple]:
        with store._connect() as conn:  # noqa: SLF001
            return [tuple(row) for row in conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name")] + [
                tuple(conn.execute("PRAGMA user_version").fetchone())]

    before = schema()
    _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    assert schema() == before
    later = store.clock() + 400 * 86400
    reopened = writer_lease.IdempotencyStore(store.path, clock=lambda: later)
    monkeypatch.setattr(write_intake_held, "sweep", lambda *_args: 0)
    write_intake_sweep.sweep(vault)
    reopened.status_summary()
    _send(_command("remember"), vault, _remember_kwargs(vault, 65))
    assert len(_held()) == 1


# --------------------------------------------------------------------------- 8b.4 the readers


def test_a_held_reference_is_redeemed_before_any_sweep(vault, monkeypatch) -> None:
    sent = {key: value for key, value in _remember_kwargs(vault, 66).items()}
    with _stuck(vault, monkeypatch):
        error = _refused("remember", vault, {**sent, "note_type": "no-such-type"})
    overrides = {"note_type": None}
    _send(_command("triage_memory"), vault, {"ref": error.kept["ref"], "action": "redeem-save", "overrides": overrides})
    assert len(_pages_titled(vault, "Queued save 66")) == 1
    assert [row["state"] for row in _rows(vault)] == ["applied"] and _held() == []


def test_another_login_reads_a_held_reference_as_not_found_and_does_not_move_it(vault, monkeypatch) -> None:
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    ref = write_intake.ref_for(held.intake_id)
    owner = local_owner_principal(surface="mcp")
    monkeypatch.setattr(write_intake, "_read_scope", lambda principal: None if principal is None else ("another-login",))

    with request_scope(owner), pytest.raises(OpError) as absent:
        write_intake.read(vault, write_intake.ref_for("0" * 32), principal=owner)
    with request_scope(owner), pytest.raises(OpError) as foreign:
        write_intake.read(vault, ref, principal=owner)

    assert foreign.value.code == absent.value.code
    assert len(_held()) == 1


def test_a_read_while_the_intake_is_still_stuck_says_that_the_input_is_received(vault, monkeypatch) -> None:
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    monkeypatch.setattr(write_intake_held, "_MOVE_SECONDS", 0.2)
    with _stuck(vault, monkeypatch), pytest.raises(OpError) as busy:
        write_intake.read(vault, write_intake.ref_for(held.intake_id))
    refusal = cli_ops.public_refusal(busy.value)
    assert refusal["code"] == "MUTATION_BUSY" and "received this save's input" in refusal["message"]
    assert held.intake_id not in refusal["message"]


def test_the_intake_list_places_the_held_inputs_and_counts_what_it_cannot_place(vault, monkeypatch) -> None:
    held = _hold(vault, monkeypatch, _owner_attempt(title="Field notes"))
    monkeypatch.setattr(write_intake_held, "_MOVE_SECONDS", 0.2)
    with _stuck(vault, monkeypatch):
        listed = write_intake.read(vault)
    assert "1 more received, not placed yet" in listed["user_summary"] and listed["items"] == []

    listed = write_intake.read(vault)

    assert [item["ref"] for item in listed["items"]] == [write_intake.ref_for(held.intake_id)]
    assert "not placed yet" not in listed["user_summary"] and _held() == []
