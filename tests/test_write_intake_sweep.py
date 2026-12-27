"""A keyed save whose process died before it answered is kept by the dead-claim sweep, once.

Each case cuts a real process mid-save, so its claim stays `executing` with the save's input and an
owner that no longer runs. The sweep writes the row that says how the save ended and lets go of the
claim's input (OpenSpec keep-every-write-attempt, tasks 5.1 to 5.3).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from textwrap import dedent

import pytest
from test_write_intake import (
    _command,
    _ledger_declaring_a_status,
    _pages_titled,
    _record_a_draft_entry,
    _remember_kwargs,
    _send,
    _send_after_deadline,
    _status_call,
    _wait_for_state,
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name

from evermatter import (
    save_protocol,
    save_settle,
    write_intake,
    write_intake_kept,
    write_intake_sweep,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

_SAVE_THEN_DIE = dedent(
    """
    import json
    import os
    import sys
    from pathlib import Path

    from evermatter import commands, graph_sync, writer_lease
    from evermatter.governance.principal import local_owner_principal, request_scope

    root, cut, sent, tool = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3]), sys.argv[4]
    if cut == "commit_receipt_written":
        write_receipt = graph_sync.write_graph_commit_receipt
        def die_after_the_receipt(vault_root, receipt):
            write_receipt(vault_root, receipt)
            os._exit(70)
        graph_sync.write_graph_commit_receipt = die_after_the_receipt
    else:
        log_phase = writer_lease.log_active_mutation_phase
        def die_at_the_phase(phase, **fields):
            log_phase(phase, **fields)
            if phase == cut:
                os._exit(70)
        writer_lease.log_active_mutation_phase = die_at_the_phase
    command = next(command for command in commands.product_commands_for("mcp") if command.name == tool)
    with request_scope(local_owner_principal(surface="mcp")):
        writer_lease.invoke_command(command, root, idempotency_key="the-save-that-died", **sent)
    """
)


def _save_and_die(vault: Path, cut: str, sent: dict, *, tool: str = "record_memory") -> None:
    """Run `sent` as a keyed save in its own process, which exits at `cut` without answering."""
    stopped = subprocess.run(
        [sys.executable, "-c", _SAVE_THEN_DIE, str(vault), cut, json.dumps(sent), tool],
        capture_output=True, text=True, check=False, timeout=120,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src")},
    )
    assert stopped.returncode == 70, stopped.stdout + stopped.stderr


def _rows(vault: Path) -> list[dict]:
    if not write_intake.store_path(vault).exists():
        return []
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT id, state, outcome, arguments, error FROM intake ORDER BY seq")]


def _claims_holding_an_input() -> int:
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        return conn.execute(
            "SELECT COUNT(*) FROM mutations WHERE arguments IS NOT NULL").fetchone()[0]


def _status(vault: Path, collection: str) -> str:
    query = {"action": "query", "collection": collection}
    (row,) = _send(_command("record_memory"), vault, query)["rows"]
    return row["status"]


@pytest.mark.parametrize(
    ("cut", "state", "outcome", "status"),
    [
        ("canonical_commit_started", "failed", {"swept": True, "outcome_unknown": True},
         "draft"),
        ("canonical_files_committed", "applied", {"swept": True, "inferred": True}, "published"),
        ("commit_receipt_written", "applied", {"swept": True, "committed": True}, "published"),
    ],
)
def test_a_save_whose_process_died_is_kept_as_it_ended_and_its_claim_lets_go_of_the_input(
        vault: Path, cut: str, state: str, outcome: dict, status: str, monkeypatch) -> None:
    """Defect: a process that died mid-save left the input only on the claim, which no reader
    showed and the next retry of the key cleared, so the save was lost."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    _save_and_die(vault, cut, _status_call(collection, "update", "published", **guards))
    assert _claims_holding_an_input() == 1

    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == (state, outcome)
    review = _command("review_memory")
    lookup = {"mode": "queued-write", "ref": write_intake.ref_for(row["id"])}
    exact = _send(review, vault, lookup)
    if outcome.get("committed"):
        # Commit evidence proves the save landed, so nothing is kept to redeem.
        assert row["arguments"] is None
        assert exact["queued_write"]["status"] == "committed"
        assert exact["user_summary"].startswith("Saved")
    else:
        assert json.loads(row["arguments"])["changes"] == {"status": "published"}
    if outcome.get("inferred"):
        assert exact["queued_write"]["state"] == "applied"
        assert exact["queued_write"]["status"] == "uncertain"
        assert exact["queued_write"]["committed"] is None
        assert exact["queued_write"]["outcome"]["inferred"] is True
        assert exact["queued_write"]["arguments"]["changes"] == {"status": "published"}
        assert "unconfirmed" in exact["user_summary"]

        monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda _root, _who: False)
        restricted = _send(review, vault, lookup)
        assert restricted["user_summary"] == exact["user_summary"]
        assert restricted["queued_write"]["status"] == "uncertain"
        assert restricted["queued_write"]["committed"] is None
        assert "outcome" not in restricted["queued_write"]
        assert "arguments" not in restricted["queued_write"]
    assert _claims_holding_an_input() == 0
    assert _status(vault, collection) == status


def test_a_sweep_cut_short_after_its_row_resumes_with_no_second_row(
        vault: Path, monkeypatch) -> None:
    """Defect: a pass that wrote the row and then failed before the claim let go wrote the row
    again on the next pass."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_commit_started", sent)

    def interrupted(*_arguments, **_options):
        raise OSError("the pass ends before the claim lets go")

    with monkeypatch.context() as cut_short:
        cut_short.setattr(writer_lease.IdempotencyStore, "settle_dead_claim", interrupted)
        assert write_intake_sweep.sweep(vault) == 0
    assert len(_rows(vault)) == 1 and _claims_holding_an_input() == 1

    assert write_intake_sweep.sweep(vault) == 1
    assert len(_rows(vault)) == 1 and _claims_holding_an_input() == 0


@pytest.mark.parametrize("recorded", [False, True], ids=["no row yet", "a row has it"])
def test_a_claim_that_ended_unknown_keeps_its_input_until_a_row_has_it(vault: Path, monkeypatch, recorded: bool) -> None:
    """The input stays in the claim until a row of the intake has it, wherever the process stops between the two."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_commit_started", sent)
    claims = writer_lease.get_manager().idempotency

    def stops(*_arguments, **_options):
        raise SystemExit

    with monkeypatch.context() as stopped, request_scope(local_owner_principal(surface="mcp")):
        stopped.setattr(write_intake_kept, "claim_hold", stops)
        with pytest.raises(SystemExit):
            writer_lease.invoke_command(_command("record_memory"), vault, idempotency_key="the-save-that-died", **sent)
    assert _rows(vault) == [] and _claims_holding_an_input() == 1
    assert write_intake_sweep.sweep(vault) == 0, "a resend may still be about to take the claim"

    with claims._connect() as conn:  # noqa: SLF001
        key, stored = conn.execute("SELECT key, arguments FROM mutations WHERE arguments IS NOT NULL").fetchone()
        conn.execute("UPDATE mutations SET updated_at = updated_at - 1000")
    if recorded:
        assert write_intake_sweep._keep_claim(vault, key, stored, False, within_window=lambda: False)  # noqa: SLF001
    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == ("failed", {"swept": True, "outcome_unknown": True})
    assert json.loads(row["arguments"])["changes"] == {"status": "published"}
    assert _claims_holding_an_input() == 0
    assert write_intake_sweep.sweep(vault) == 0 and len(_rows(vault)) == 1


def _unknown_with_a_row(vault: Path, cut: str = "canonical_commit_started") -> tuple[str, str, dict]:
    """A save whose claim ended as unknown while the store still knows its token, and whose row is written: the
    collection, the claim and the call."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, cut, sent)
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        key, stored = conn.execute("SELECT key, arguments FROM mutations WHERE arguments IS NOT NULL").fetchone()
        conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id, state = 'completed', result = ?, "
                     "owner = NULL WHERE key = ?",
                     (save_protocol.new_token(), writer_lease._OUTCOME_UNKNOWN_PAYLOAD, key))  # noqa: SLF001
    assert write_intake_sweep._keep_claim(vault, key, stored, False, within_window=lambda: False)  # noqa: SLF001
    return collection, key, sent


@pytest.mark.parametrize("cut_short", [False, True], ids=["one-pass", "stopped-before-the-claim-ends"])
@pytest.mark.parametrize("landed", [False, True])
def test_the_row_of_an_unknown_save_ends_as_the_store_decided(
        vault: Path, monkeypatch, landed: bool, cut_short: bool) -> None:
    """What the store answers ends the claim and its row alike, so a redeem can run a save that was cancelled."""
    _collection, _key, _sent = _unknown_with_a_row(vault)
    monkeypatch.setattr(save_settle, "settle", lambda _root, asked: save_settle.Settled(asked, landed))
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET updated_at = updated_at - 1000 WHERE arguments IS NOT NULL")

    if cut_short:
        with monkeypatch.context() as stopped:
            stopped.setattr(writer_lease.IdempotencyStore, "settle_dead_claim",
                            lambda *_arguments, **_options: (_ for _ in ()).throw(OSError("the pass ends here")))
            assert write_intake_sweep.sweep(vault) == 0
        assert _claims_holding_an_input() == 1
    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert row["state"] == ("applied" if landed else "failed")
    assert (row["arguments"] is None) is landed
    assert landed or json.loads(row["error"]) | {"remediation": ""} == {
        "code": "SAVE_NOT_LANDED", "message": "Nothing was saved.", "remediation": "", "committed": False}
    assert _claims_holding_an_input() == 0


@pytest.mark.parametrize("answers", ["saved", "cancelled", "cannot-be-asked"])
def test_a_redeem_of_an_unknown_save_asks_the_store_first(vault: Path, monkeypatch, answers: str) -> None:
    """The store decides an open save before its redeem is answered."""
    collection, _key, _sent = _unknown_with_a_row(vault)
    ref = write_intake.ref_for(_rows(vault)[0]["id"])

    def settle(_root, asked):
        if answers == "cannot-be-asked":
            raise save_settle.not_known()
        return save_settle.Settled(asked, answers == "saved")

    monkeypatch.setattr(save_settle, "settle", settle)
    redeem = {"ref": ref, "action": "redeem-save"}
    if answers == "cannot-be-asked":
        with pytest.raises(OpError) as refused:
            _send(_command("triage_memory"), vault, redeem)
        assert refused.value.code == "KEPT_SAVE_NEEDS_OWNER"
        assert _claims_holding_an_input() == 1
    else:
        reply = _send(_command("triage_memory"), vault, redeem)
        assert reply["redeemed"] == {"ref": ref, "state": "applied"}
        assert (reply.get("outcome") == "already_applied") is (answers == "saved")
        assert _claims_holding_an_input() == 0
    assert _status(vault, collection) == ("published" if answers == "cancelled" else "draft")


@pytest.mark.parametrize("open_token", [False, True])
def test_nothing_is_inferred_for_an_unknown_save_that_the_store_can_still_decide(vault: Path, open_token: bool) -> None:
    """A page that holds the text says nothing about a save that the store can still decide."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_files_committed", sent)
    key = _claim_key_holding_an_input()
    if open_token:
        with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
            conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE key = ?",
                         (save_protocol.new_token(), key))
    unknown = writer_lease._mutation_outcome_unknown_error()  # noqa: SLF001
    unknown.claim_key = key

    with request_scope(local_owner_principal(surface="mcp")):
        write_intake_kept._keep_exit(vault, _command("record_memory"), sent, unknown)  # noqa: SLF001

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == (
        ("failed", {"outcome_unknown": True}) if open_token else ("applied", {"inferred": True}))


@pytest.mark.parametrize("landed", [False, True])
def test_a_dead_claim_of_the_save_core_ends_as_the_store_decided(vault: Path, monkeypatch, landed: bool) -> None:
    """Defect: judged by its target alone, a save that can never land read as unknown, so it was not sent again. Then its
    refusal said that it had created no page, though it was for one that exists."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    _save_and_die(vault, "canonical_commit_started", _status_call(collection, "update", "published", **guards))
    token = save_protocol.new_token()
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE arguments IS NOT NULL", (token,))
    monkeypatch.setattr(save_settle, "settle", lambda _root, asked: save_settle.Settled(asked, landed))

    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == (
        "applied" if landed else "failed", {"swept": True, "committed": landed})
    assert landed or json.loads(row["error"])["message"] == "Nothing was saved."
    assert _claims_holding_an_input() == 0


@pytest.mark.parametrize("landed", [False, True])
def test_the_sweep_leaves_a_claim_whose_core_still_commits(vault: Path, monkeypatch, landed: bool) -> None:
    """The store cannot say yet how the save ends. The claim keeps its input and no row is written until it can."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    _save_and_die(vault, "canonical_commit_started", _status_call(collection, "update", "published", **guards))
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE arguments IS NOT NULL",
                     (save_protocol.new_token(),))

    def still_commits(_root, _token):
        raise save_settle.not_known()

    with monkeypatch.context() as commits:
        commits.setattr(save_settle, "settle", still_commits)
        assert [write_intake_sweep.sweep(vault) for _ in range(2)] == [0, 0]
    assert _rows(vault) == [] and _claims_holding_an_input() == 1

    monkeypatch.setattr(save_settle, "settle", lambda _root, asked: save_settle.Settled(asked, landed))
    assert write_intake_sweep.sweep(vault) == 1
    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == (
        "applied" if landed else "failed", {"swept": True, "committed": landed})
    assert _claims_holding_an_input() == 0


@pytest.mark.parametrize("by_the_core", [False, True])
def test_a_retry_beside_the_sweep_saves_once_and_leaves_no_row_that_says_otherwise(
        vault: Path, monkeypatch, by_the_core: bool) -> None:
    """Defect: the sweep read that a dead save had written nothing, a retry then took the claim and saved, and the
    sweep filed the save as never made, with its input. The person was asked to send again what the page held.

    With a token the sweep took it from the retry's claim too, so a retry that died could not be settled either."""
    sent = _remember_kwargs(vault, 71)
    _save_and_die(vault, "canonical_commit_started", sent, tool="remember")
    claims = writer_lease.get_manager().idempotency
    if by_the_core:
        with claims._connect() as conn:  # noqa: SLF001
            conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE arguments IS NOT NULL", (save_protocol.new_token(),))
    came, replies = threading.Event(), []

    def resend() -> None:
        with request_scope(local_owner_principal(surface="mcp")):
            try:
                replies.append(writer_lease.invoke_command(
                    _command("remember"), vault, idempotency_key="the-save-that-died", **sent))
            finally:
                came.set()

    retry = threading.Thread(target=resend, daemon=True)
    wait = writer_lease.IdempotencyStore._wait_for_terminal  # noqa: SLF001

    def waits(*arguments, **options):
        came.set()
        return wait(*arguments, **options)

    def beside(decided):
        """What the sweep reads of the dead save, and the retry that comes before the sweep has filed it."""
        def read(*arguments, **options):
            found = decided(*arguments, **options)
            if retry.ident is None:
                retry.start()
                assert came.wait(60), "the retry neither ended nor waits"
            return found
        return read

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_wait_for_terminal", waits)
    monkeypatch.setattr(save_settle, "settle", beside(lambda _root, token: save_settle.Settled(token, saved=False)))
    monkeypatch.setattr(write_intake_sweep, "_target_verdict", beside(write_intake_sweep._target_verdict))  # noqa: SLF001

    write_intake_sweep.sweep(vault)
    retry.join(60)

    (reply,) = replies
    assert reply["user_summary"].startswith("Saved"), reply
    assert len(_pages_titled(vault, "Queued save 71")) == 1
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        listed = conn.execute("SELECT state FROM intake WHERE state != 'applied' AND superseded_at IS NULL").fetchall()
    assert listed == [], "the person is asked to send it again"
    assert _claims_holding_an_input() == 0


def _cancelled_with_a_row(vault: Path, monkeypatch, number: int) -> tuple[str, dict]:
    """A new page whose process died and whose token the store then holds as cancelled, filed by the sweep: the
    reference of its row and the call."""
    sent = _remember_kwargs(vault, number)
    _save_and_die(vault, "canonical_commit_started", sent, tool="remember")
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE arguments IS NOT NULL",
                     (save_protocol.new_token(),))
    monkeypatch.setattr(save_settle, "settle", lambda _root, asked: save_settle.Settled(asked, saved=False))
    assert write_intake_sweep.sweep(vault) == 1
    (row,) = _rows(vault)
    return write_intake.ref_for(row["id"]), sent


@pytest.mark.parametrize("order", ["redeem-then-resend", "resend-then-redeem", "resend-while-the-redeem-starts"])
def test_a_cancelled_save_is_made_once_by_its_redeem_and_its_resend(vault: Path, monkeypatch, order: str) -> None:
    """The redeem of a cancelled save and the same call sent again have one claim, in whichever order they come."""
    from evermatter import write_intake_redeem

    ref, sent = _cancelled_with_a_row(vault, monkeypatch, 72)

    def resend() -> dict:
        with request_scope(local_owner_principal(surface="mcp")):
            return writer_lease.invoke_command(
                _command("remember"), vault, idempotency_key="the-save-that-died", **sent)

    replies = []
    if order == "resend-then-redeem":
        replies.append(resend())
    elif order == "resend-while-the-redeem-starts":
        first = write_intake_redeem._first_claim  # noqa: SLF001

        def overtaken(*arguments):
            found = first(*arguments)
            assert found is not None
            replies.append(resend())
            return found

        monkeypatch.setattr(write_intake_redeem, "_first_claim", overtaken)
    redeemed = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"})
    if not replies:
        replies.append(resend())

    assert redeemed["redeemed"]["ref"] == ref
    assert replies[0]["user_summary"].startswith("Saved"), replies
    assert len(_pages_titled(vault, "Queued save 72")) == 1
    assert [row["state"] for row in _rows(vault)] == ["applied"]


def test_a_resend_that_finds_its_save_cancelled_ends_the_row_that_did_not_know(vault: Path, monkeypatch) -> None:
    """A resend that hears from the store that its save was cancelled ends the row too, also when it is then refused."""
    collection, key, sent = _unknown_with_a_row(vault)
    monkeypatch.setattr(save_settle, "settle", lambda _root, asked: save_settle.Settled(asked, saved=False))

    def refuses(*_arguments, **_options):
        raise OpError("INVALID_RECORD", "The entry is not valid.", "Correct it.", details={"committed": False})

    command = replace(_command("record_memory"), leaf=refuses)
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises(OpError):
        writer_lease.invoke_command(command, vault, idempotency_key="the-save-that-died", **sent)

    row = _rows(vault)[0]
    assert (row["state"], json.loads(row["error"])["code"]) == ("failed", "SAVE_NOT_LANDED"), key
    assert _status(vault, collection) == "draft"


@pytest.mark.parametrize("then", ["saved", "cancelled", "cancelled-and-refused"])
def test_a_resend_that_the_store_cannot_answer_yet_is_queued_and_ends_as_the_store_decides(
        vault: Path, monkeypatch, then: str) -> None:
    """The queue asks the store again in the save's turn. Once the store has cancelled the first attempt, the receipt
    ends as the second one does."""
    collection = _ledger_declaring_a_status(vault, "draft, published, retired")
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_commit_started", sent)
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("UPDATE mutations SET core_token = ?, core_attempt = attempt_id WHERE arguments IS NOT NULL",
                     (save_protocol.new_token(),))
    if then == "cancelled-and-refused":
        _send(_command("record_memory"), vault, _status_call(collection, "update", "retired", **guards))

    answers = threading.Event()

    def settle(_root, asked):
        if not answers.is_set():
            raise save_settle.not_known()
        return save_settle.Settled(asked, then == "saved")

    monkeypatch.setattr(save_settle, "settle", settle)
    write_intake.start(vault)
    try:
        with request_scope(local_owner_principal(surface="mcp")):
            queued = writer_lease.invoke_command(
                _command("record_memory"), vault, idempotency_key="the-save-that-died", **sent)["queued_write"]
        assert _rows(vault)[0]["arguments"] is not None
        answers.set()
        ended = _wait_for_state(vault, queued["ref"], "failed" if then == "cancelled-and-refused" else "applied")
    finally:
        write_intake.stop(vault)

    if then == "cancelled-and-refused":
        assert ended["error"]["committed"] is False, ended
        assert ended["error"]["code"] != "MUTATION_OUTCOME_UNKNOWN", ended
    assert _status(vault, collection) == {
        "saved": "draft", "cancelled": "published", "cancelled-and-refused": "retired"}[then]


@pytest.mark.parametrize("expired", [False, True])
def test_a_dead_create_requires_recent_canonical_absence_to_allow_redeeming(vault, monkeypatch, expired):
    from test_write_intake_redeem import _redeem
    from test_write_no_loss import _mcp, _mcp_call

    sent = _remember_kwargs(vault, 71)
    _save_and_die(vault, "canonical_commit_started", sent, tool="remember")
    if expired:
        with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
            conn.execute("UPDATE mutations SET updated_at=updated_at-1000 WHERE arguments IS NOT NULL")
    assert write_intake_sweep.sweep(vault) == 1

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        saved = conn.execute("SELECT id, state, outcome FROM intake").fetchone()
    intake_id, state, outcome = saved
    assert state == "failed"
    if expired:
        assert json.loads(outcome) == {"swept": True, "outcome_unknown": True}
    else:
        assert json.loads(outcome) == {"swept": True, "committed": False}
        (row,) = _rows(vault)
        assert json.loads(row["error"])["message"] == "The save did not create its destination."
        reply = _mcp_call(_mcp(monkeypatch), "manage_memory", _redeem(write_intake.ref_for(intake_id), {}))
        assert reply["redeemed"]["state"] == "applied"


def test_a_claim_whose_save_still_runs_is_left_alone(vault: Path, monkeypatch) -> None:
    """Defect: a sweep that settled a running save's claim recorded it failed while it
    committed."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    entered, release = threading.Event(), threading.Event()
    log_phase = writer_lease.log_active_mutation_phase

    def hold_at_the_commit(phase, **fields):
        log_phase(phase, **fields)
        if phase == "canonical_commit_started":
            entered.set()
            assert release.wait(30)

    monkeypatch.setattr(writer_lease, "log_active_mutation_phase", hold_at_the_commit)
    sent = _status_call(collection, "update", "published", **guards)
    keyed = {**sent, "idempotency_key": "a-save-that-runs"}
    save = threading.Thread(target=_send, args=(_command("record_memory"), vault, keyed),
                            daemon=True)
    save.start()
    try:
        assert entered.wait(30)
        assert write_intake_sweep.sweep(vault) == 0
        assert _rows(vault) == [] and _claims_holding_an_input() == 1
    finally:
        release.set()
        save.join(30)
    assert _claims_holding_an_input() == 0
    assert _status(vault, collection) == "published"


def test_past_a_full_cap_a_save_whose_process_died_is_listed_without_its_input(
        vault: Path, monkeypatch) -> None:
    """Defect: at a full cap the sweep wrote no row, so the claim kept the input on every pass
    and no reader showed the save."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_BYTES", "1")
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_commit_started", sent)

    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], row["arguments"]) == ("failed", None)
    assert _claims_holding_an_input() == 0


def _claim_key_holding_an_input() -> str:
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        (key,) = conn.execute("SELECT key FROM mutations WHERE arguments IS NOT NULL").fetchone()
    return key


@pytest.mark.parametrize(
    ("state", "naming_column"),
    [("queued", "replay_key"), (write_intake_kept.REDEEMING, "redeem_key")],
)
def test_a_claim_that_an_open_receipt_or_a_redeem_names_is_left_to_it(
        vault: Path, state: str, naming_column: str) -> None:
    """Defect: the sweep kept a second row for a save whose open receipt or redeem already settles
    the claim, so the owner saw it twice and could redeem it twice."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    _save_and_die(vault, "canonical_commit_started",
                  _status_call(collection, "update", "published", **guards))
    # The entry that a process wrote for this claim before it died: an open receipt names the claim
    # as the key its replay settles through, and a redeem names it as the key it runs under.
    with write_intake._write(vault, create=True) as conn:  # noqa: SLF001
        write_intake._add_replay_key(conn)  # noqa: SLF001
        conn.execute(
            f"INSERT INTO intake (id, command, arguments, principal, state, accepted_at, "
            f"updated_at, next_attempt_at, {naming_column}) "
            f"VALUES ('entry-1', 'record_memory', '{{}}', '{{}}', ?, 0, 0, 0, ?)",
            (state, _claim_key_holding_an_input()),
        )

    assert write_intake_sweep.sweep(vault) == 0

    assert [row["state"] for row in _rows(vault)] == [state]
    assert _claims_holding_an_input() == 1


def test_a_queued_saves_replay_keeps_no_input_on_its_claim(
        vault: Path, managers, drainer, monkeypatch) -> None:
    """Defect: a drainer replay whose claim kept the input would be swept, after its process died,
    into a second row for a save that its queued row already holds."""
    entered, release = threading.Event(), threading.Event()
    log_phase = writer_lease.log_active_mutation_phase

    def hold_at_the_commit(phase, **fields):
        log_phase(phase, **fields)
        if phase == "canonical_commit_started":
            entered.set()
            assert release.wait(30)

    monkeypatch.setattr(writer_lease, "log_active_mutation_phase", hold_at_the_commit)
    receipt = _send_after_deadline(_command("remember"), vault, _remember_kwargs(vault, 1))
    try:
        assert entered.wait(30)
        assert _claims_holding_an_input() == 0
        assert write_intake_sweep.sweep(vault) == 0
        assert [row["state"] for row in _rows(vault)] == ["applying"]
    finally:
        release.set()
    _wait_for_state(vault, receipt["queued_write"]["ref"], "applied")


# --- OpenSpec settle-unknown-save-outcomes, tasks 4.2 and 4.3: evidence settles an unknown save before it is named.

_OBSERVATION = {"path": "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md",
                "operation": "add", "category": "operating_constraint", "content": "Evidence settles a lost answer"}


def _a_give_up_whose_request(vault: Path, holder, monkeypatch, *, commits: bool, observation=_OBSERVATION) -> str:
    """Queue `_OBSERVATION`; each replay runs the request when it `commits`, then loses its acknowledgement, until
    the save gives up at the head. The target check cannot read the note, so only the claim can settle the row."""
    from test_write_intake import _Hold

    from evermatter import write_intake_target

    monkeypatch.setenv("EVERMATTER_WRITE_INTAKE_HEAD_WAIT_SECONDS", "1")
    monkeypatch.setattr(write_intake_target, "check", lambda *_args, **_kwargs: "unknown")
    real = write_intake.invoke_in_background

    def unacknowledged(principal, descriptor, command, *args, **kwargs):
        if command.name == "observe_memory":
            if commits:
                real(principal, descriptor, command, *args, **kwargs)
            raise OpError("MUTATION_ACKNOWLEDGEMENT_PENDING", "the store did not confirm the save", "Retry shortly.",
                          details={"committed": None, "status": "retryable"})
        return real(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", unacknowledged)
    with _Hold(holder, vault):
        ref = _send(_command("observe_memory"), vault, observation)["queued_write"]["ref"]
    _wait_for_state(vault, ref, "failed")
    monkeypatch.setattr(write_intake, "invoke_in_background", real)
    return ref


def _held(vault: Path) -> int:
    return (vault / _OBSERVATION["path"]).read_text(encoding="utf-8").count(_OBSERVATION["content"])


@pytest.mark.parametrize("first", ["the-sweep", "a-resend", "agent-settlement", "settlement-after-sweep"])
def test_a_give_up_whose_request_committed_ends_applied_by_its_claim(
    vault: Path, managers, drainer, monkeypatch, first: str,
) -> None:
    """Defect: a queued save whose request committed after its acknowledgement was lost stayed "not confirmed", and
    its resend wrote the observation a second time (task 4.2)."""
    from evermatter import write_intake_settle, write_intake_unknown
    _writer, holder = managers
    ref = _a_give_up_whose_request(vault, holder, monkeypatch, commits=True)
    assert _held(vault) == 1

    if first in ("the-sweep", "settlement-after-sweep"):
        assert write_intake_unknown.sweep_claims(vault) == 1
    if first == "a-resend":
        resent = _send(_command("observe_memory"), vault, _OBSERVATION)
        assert resent.get("state") == "applied" or resent.get("committed") is True, resent
    if first in ("agent-settlement", "settlement-after-sweep"):
        with request_scope(local_owner_principal(surface="mcp")):
            settled = write_intake_settle.prepare(vault, ref, "settle", "landed", "The page holds the observation.")
            unchanged = write_intake_settle.prepare(vault, ref, "settle", "superseded", "The person asked again.")
        assert settled["settled"] == {"ref": ref, "outcome": "landed"}
        assert unchanged["settled"] == {"ref": ref, "outcome": "landed"}
    assert _wait_for_state(vault, ref, "applied")
    assert _held(vault) == 1


def test_a_claim_that_stays_unknown_leaves_its_row_runs_nothing_and_is_read_once(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect if a final claim were read on every pass: each pass would read the idempotency store again for rows that
    no claim can settle (task 4.2)."""
    from evermatter import write_intake_unknown

    _writer, holder = managers
    ref = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False)
    reads = []
    stands = write_intake_unknown.stands
    monkeypatch.setattr(write_intake_unknown, "stands", lambda *args: reads.append(args) or stands(*args))

    assert write_intake_unknown.sweep_claims(vault) == 0
    assert write_intake_unknown.sweep_claims(vault) == 0

    assert len(reads) == 1
    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "failed"
    assert _held(vault) == 0


def test_rows_whose_claims_stay_open_do_not_starve_older_rows(vault: Path, managers, drainer, monkeypatch) -> None:
    """Defect: each claim step read only the newest rows, so once a full step of rows stayed open, such as commits that
    owe their head report through an outage, no pass reached an older row."""
    from evermatter import context_refs, write_intake_unknown

    _writer, holder = managers
    sweep, read = write_intake_unknown.sweep_claims, []
    # Only this test's steps run: the drainer's own step would mark a final claim read or move the cursor.
    monkeypatch.setattr(write_intake_unknown, "sweep_claims", lambda _vault: 0)
    older = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False)
    # Another observation: a resend of the same one would read the first row's claim as it met that row.
    newer = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False,
                                     observation={**_OBSERVATION, "content": "A second answer was lost"})
    refs = {context_refs.parse_ref(ref, write_intake.NAMESPACE): ref for ref in (older, newer)}
    monkeypatch.setattr(write_intake_unknown, "STEP_ROWS", 1)
    monkeypatch.setattr(write_intake_unknown, "settle_by_claims",
                        lambda _vault, row, **_kwargs: read.append(refs[row["id"]]) or "open")

    for _ in range(4):
        sweep(vault)

    # The step below the oldest row reads none, and the next one starts at the newest again.
    assert read == [newer, older, newer]


def test_an_unconfirmed_call_can_check_its_claim_while_an_unrelated_receipt_writer_runs(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    from evermatter import write_intake_unknown

    writer, holder = managers
    ref = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False)
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    with sqlite3.connect(writer.idempotency.path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        assert write_intake_unknown.hold_of(vault, intake_id, window=600, now=time.time()) is None

    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "failed"
    assert _held(vault) == 0


def test_a_locked_replay_namespace_leaves_the_unknown_save_unresolved(
    vault: Path, managers, drainer, monkeypatch, _intake_bounds_off_the_runner_clock,
) -> None:
    from evermatter import write_intake_unknown, writer_lease

    monkeypatch.setattr(writer_lease, "_FOREGROUND_CLAIM_READ_SECONDS", _intake_bounds_off_the_runner_clock["claim_read"])
    writer, holder = managers
    ref = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False)
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    write_intake.stop(vault)
    # Rollback mode makes the exclusive lock block readers as well as writers.
    with sqlite3.connect(writer.idempotency.path, isolation_level=None) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        conn.execute("BEGIN EXCLUSIVE")
        monkeypatch.setattr(
            writer_lease, "_FOREGROUND_CLAIM_READ_SECONDS", _intake_bounds_off_the_runner_clock["claim_read"])
        started = time.monotonic()
        held = write_intake_unknown.hold_of(vault, intake_id, window=600, now=time.time())
        assert time.monotonic() - started < 1
        assert held == "open"

    assert write_intake.read(vault, ref=ref)["queued_write"]["state"] == "failed"
    assert _held(vault) == 0


def _as_an_earlier_release_left_them(vault: Path) -> None:
    """Model earlier unknown rows with no classification and no terminal for the queued generation."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET read_first = NULL, read_first_at = NULL, claim_key = NULL, "
                     "generation = CASE WHEN kept_custody = 0 THEN generation + 1 ELSE generation END, "
                     "claim_read_at = NULL, argument_digest = CASE WHEN kept_custody = 1 THEN argument_digest END, "
                     "resolved_target = CASE WHEN kept_custody = 1 THEN resolved_target END "
                     "WHERE error_code = 'MUTATION_OUTCOME_UNKNOWN'")


def _read_first_of(vault: Path, ref: str) -> tuple:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute("SELECT state, read_first, outcome FROM intake WHERE id = ?",
                            (ref.removeprefix(write_intake.REF_PREFIX),)).fetchone()


def test_retry_before_the_sweep_closes_an_earlier_releases_unknown_observation(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    _writer, holder = managers
    ref = _a_give_up_whose_request(vault, holder, monkeypatch, commits=False)
    _as_an_earlier_release_left_them(vault)
    assert _read_first_of(vault, ref)[:2] == ("failed", None)

    _send(_command("observe_memory"), vault, _OBSERVATION)

    assert _read_first_of(vault, ref)[0] != "failed"
    assert _held(vault) == 1


def test_one_pass_settles_and_classifies_the_unknown_saves_that_an_earlier_release_left(
    vault: Path, managers, drainer, monkeypatch,
) -> None:
    """Defect: an upgraded store's unknown saves carried no read-first mark and no evidence, so an edit that had
    landed stayed "not confirmed" and an edit that may have been overtaken was told to resend (task 4.3)."""
    from test_write_intake import _Hold
    from test_write_intake_notice import _login

    from evermatter import write_intake_target, write_intake_unknown
    from evermatter.governance.principal import request_scope

    _writer, holder = managers
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    matching = _status_call(collection, "update", "published", **guards)
    real, check = write_intake.invoke_in_background, write_intake_target.check

    def lost(principal, descriptor, command, *args, **kwargs):
        if command.name == "record_memory":
            real(principal, descriptor, command, *args, **kwargs)  # the edit lands; its answer is lost
        if command.name in ("record_memory", "observe_memory"):  # nosemgrep: ep-word-membership -- test stub
            raise OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                          details={"status": "unknown", "committed": None})
        return real(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", lost)
    monkeypatch.setattr(write_intake_target, "check", lambda *_args, **_kwargs: "unknown")
    with _Hold(holder, vault):
        queued_edit = _send(_command("record_memory"), vault, matching)["queued_write"]["ref"]
        queued_observation = _send(_command("observe_memory"), vault, _OBSERVATION)["queued_write"]["ref"]
    _wait_for_state(vault, queued_edit, "failed")
    _wait_for_state(vault, queued_observation, "failed")
    monkeypatch.setattr(write_intake, "invoke_in_background", real)
    monkeypatch.setattr(write_intake_target, "check", check)
    with request_scope(_login("login-a")):
        # Seed the older edit without creating another collection or queueing another write.
        kept_edit = write_intake_kept.keep_exit(
            vault, _command("record_memory"), _status_call(collection, "update", "draft", **guards),
            OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer", details={"committed": None}),
        ).kept["ref"]
        kept_observation = write_intake_kept.keep_exit(
            vault, _command("observe_memory"), {**_OBSERVATION, "content": "A kept observation"},
            OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer", details={"committed": None}),
        ).kept["ref"]
    _as_an_earlier_release_left_them(vault)

    # A match cannot settle an earlier row while its claim may still write.
    with monkeypatch.context() as active_claim:
        active_claim.setattr(write_intake_unknown, "stands", lambda *_args: ("open", None))
        assert write_intake_unknown.sweep_unclassified(vault) == 0
        assert _read_first_of(vault, queued_edit)[:2] == ("failed", None)
    # With no surviving claim, classify and infer from the target.
    assert write_intake_unknown.sweep_unclassified(vault) == 1

    state, _mark, outcome = _read_first_of(vault, queued_edit)
    assert (state, json.loads(outcome).get("inferred")) == ("applied", True)
    assert _read_first_of(vault, kept_edit)[:2] == ("failed", 1)
    assert _read_first_of(vault, queued_observation)[:2] == ("failed", 0)
    assert _read_first_of(vault, kept_observation)[:2] == ("failed", 0)
    assert write_intake_unknown.sweep_unclassified(vault) == 0

    _send(_command("observe_memory"), vault, _OBSERVATION)
    assert _read_first_of(vault, queued_observation)[0] != "failed"
    assert _held(vault) == 1


def test_a_classification_pass_stops_at_its_argument_bound_and_takes_at_least_one_row(
    vault: Path, monkeypatch,
) -> None:
    """Defect if a pass parsed every unmarked row: an upgraded store with large saves would hold one pass for all of
    them (task 4.3). The bound is lowered here; its shipped value is 16 MiB."""
    from test_write_intake_notice import _keep_as, _login

    from evermatter import write_intake_unknown

    assert write_intake_unknown.STEP_ARGUMENT_BYTES == 16 * 1024 * 1024
    refs = [_keep_as(vault, _login("login-a"), f"{'🧭' * 48} {n}", unknown=True) for n in range(3)]
    _as_an_earlier_release_left_them(vault)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        size, characters = conn.execute(
            "SELECT MAX(LENGTH(CAST(arguments AS BLOB))), MAX(LENGTH(arguments)) FROM intake"
        ).fetchone()
    assert size > 2 * characters
    monkeypatch.setattr(write_intake_unknown, "STEP_ARGUMENT_BYTES", size)

    write_intake_unknown.sweep_unclassified(vault)
    marked = [_read_first_of(vault, ref)[1] is not None for ref in refs]
    write_intake_unknown.sweep_unclassified(vault)

    assert sum(marked) == 1
    assert sum(_read_first_of(vault, ref)[1] is not None for ref in refs) == 2
