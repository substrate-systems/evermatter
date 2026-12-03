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
from test_write_intake import _ledger_declaring_a_status, _record_a_draft_entry, _send, _status_call
from test_write_no_loss import _command

from exomem import write_intake, write_intake_sweep, writer_lease

_SAVE_THEN_DIE = dedent(
    """
    import json
    import os
    import sys
    from pathlib import Path

    from exomem import commands, graph_sync, writer_lease
    from exomem.governance.principal import local_owner_principal, request_scope

    root, cut, sent = Path(sys.argv[1]), sys.argv[2], json.loads(sys.argv[3])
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
    record = next(command for command in commands.product_commands_for("mcp")
                  if command.name == "record_memory")
    with request_scope(local_owner_principal(surface="mcp")):
        writer_lease.invoke_command(record, root, idempotency_key="the-save-that-died", **sent)
    """
)


def _save_and_die(vault: Path, cut: str, sent: dict) -> None:
    """Run `sent` as a keyed save in its own process, which exits at `cut` without answering."""
    stopped = subprocess.run(
        [sys.executable, "-c", _SAVE_THEN_DIE, str(vault), cut, json.dumps(sent)],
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
            "SELECT state, outcome, arguments FROM intake ORDER BY seq")]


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
        vault: Path, cut: str, state: str, outcome: dict, status: str) -> None:
    """Defect: a process that died mid-save left the input only on the claim, which no reader
    showed and the next retry of the key cleared, so the save was lost."""
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    _save_and_die(vault, cut, _status_call(collection, "update", "published", **guards))
    assert _claims_holding_an_input() == 1

    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], json.loads(row["outcome"])) == (state, outcome)
    if outcome.get("committed"):
        # Commit evidence proves the save landed, so nothing is kept to redeem.
        assert row["arguments"] is None
    else:
        assert json.loads(row["arguments"])["changes"] == {"status": "published"}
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
    monkeypatch.setenv("EXOMEM_KEPT_WRITE_MAX_BYTES", "1")
    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    sent = _status_call(collection, "update", "published", **guards)
    _save_and_die(vault, "canonical_commit_started", sent)

    assert write_intake_sweep.sweep(vault) == 1

    (row,) = _rows(vault)
    assert (row["state"], row["arguments"]) == ("failed", None)
    assert _claims_holding_an_input() == 0
