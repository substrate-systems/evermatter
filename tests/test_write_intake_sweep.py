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
from pathlib import Path
from textwrap import dedent

import pytest
from test_write_intake import (
    _command,
    _ledger_declaring_a_status,
    _record_a_draft_entry,
    _remember_kwargs,
    _send,
    _send_after_deadline,
    _status_call,
    _wait_for_state,
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name

from evermatter import write_intake, write_intake_kept, write_intake_sweep, writer_lease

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
            "SELECT id, state, outcome, arguments FROM intake ORDER BY seq")]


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

    def interrupted(self, key, commit_evidence):
        raise OSError("the pass ends before the claim lets go")

    with monkeypatch.context() as cut_short:
        cut_short.setattr(writer_lease.IdempotencyStore, "settle_dead_claim", interrupted)
        assert write_intake_sweep.sweep(vault) == 0
    assert len(_rows(vault)) == 1 and _claims_holding_an_input() == 1

    assert write_intake_sweep.sweep(vault) == 1
    assert len(_rows(vault)) == 1 and _claims_holding_an_input() == 0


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
