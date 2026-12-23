"""A save that landed closes its kept row later, when its landing could not close it in time.

The landing gives that settlement a short bound. Past it the row stayed open: its sender heard of a failed save that
is saved, and a redeem of the row wrote it a second time. The completed claim of the landed call proves the landing
(OpenSpec keep-every-write-attempt, decision 15).
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_write_intake import _command, _Hold, _send
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name

from evermatter import write_intake, write_intake_redeem, write_intake_sweep, writer_lease
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

PAGE = "Knowledge Base/Notes/Insights/percentage-based-feature-flag-rollout.md"
LINE = "A second check of the cohort runs at noon."
#: Two saves of the line. An observation is added again each time it is sent, and an edit reaches the dispatcher in
#: another shape than the one it was sent in.
SAVES = {
    "observation": ("observe_memory", {"path": PAGE, "operation": "add", "category": "fact", "content": LINE}),
    "edit": ("edit_memory", {"path": PAGE, "why": "Add the noon check.", "operation": {
        "kind": "edit_section", "heading": "Where it applies", "new_string": f"\n{LINE}\n"}}),
}


@pytest.fixture(autouse=True)
def _refuse_when_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    """A busy save is refused with its input kept, never queued."""
    monkeypatch.setenv("EVERMATTER_BUSY_INTAKE", "0")
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0")


def _row(vault: Path) -> dict:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        (row,) = conn.execute("SELECT * FROM intake WHERE kept_custody = 1").fetchall()
    return dict(row)


def _refused(vault: Path, holder: writer_lease.LeaseManager, save: str = "observation", **send) -> str:
    """Send the save while another save holds the vault; return the reference of the row that keeps it."""
    command, sent = SAVES[save]
    with _Hold(holder, vault), pytest.raises(OpError) as refused:
        _send(_command(command), vault, sent, **send)
    assert refused.value.code == "MUTATION_BUSY"
    return refused.value.kept["ref"]


def _landed_without_settling(vault: Path, monkeypatch: pytest.MonkeyPatch, save: str = "observation", **send) -> None:
    """Send the save again: it lands, and the write that settles its kept row runs out of its bound."""
    @contextmanager
    def too_slow(*_args, **_kwargs):
        raise TimeoutError
        yield  # pragma: no cover - makes this a context manager

    command, sent = SAVES[save]
    with monkeypatch.context() as patch:
        patch.setattr(kept, "_transaction", too_slow)
        _send(_command(command), vault, sent, **send)
    assert _times_written(vault) == 1
    assert _row(vault)["state"] == kept.KEPT


def _redeem(vault: Path, ref: str) -> dict:
    with request_scope(local_owner_principal(surface="mcp")):
        return write_intake_redeem.redeem(vault, ref, {})


def _times_written(vault: Path) -> int:
    return (vault / PAGE).read_text(encoding="utf-8").count(LINE)


@pytest.mark.parametrize("save", SAVES)
def test_the_sweep_closes_a_kept_save_whose_resend_landed_and_could_not_settle_it(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, save: str,
) -> None:
    """Defect: nothing ever settled the row, so each later reply named a failed save that is saved."""
    writer, holder = managers
    ref = _refused(vault, holder, save)
    assert write_intake_sweep.sweep(vault, writer) == 0  # nothing has landed yet
    _landed_without_settling(vault, monkeypatch, save)

    assert write_intake_sweep.sweep(vault, writer) == 1

    row = _row(vault)
    assert (row["state"], row["arguments"], row["error_code"]) == (write_intake.APPLIED, None, None)
    with request_scope(local_owner_principal(surface="mcp")):
        assert write_intake.read(vault, ref)["queued_write"]["status"] == write_intake.COMMITTED
        assert "unsettled_writes" not in write_intake.with_unsettled_writes(vault, {"user_summary": "Updated."})
    assert write_intake_sweep.sweep(vault, writer) == 0


@pytest.mark.parametrize("save", SAVES)
def test_a_redeem_of_a_kept_save_whose_resend_landed_writes_nothing(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, save: str,
) -> None:
    """Defect: before any sweep, the redeem added the observation a second time, or said that the page had changed."""
    _writer, holder = managers
    ref = _refused(vault, holder, save)
    _landed_without_settling(vault, monkeypatch, save)

    reply = _redeem(vault, ref)

    assert (reply["outcome"], reply["mutated"]) == ("already_applied", False)
    assert _times_written(vault) == 1
    assert _row(vault)["state"] == write_intake.APPLIED


def test_a_redeem_that_cannot_check_for_a_landing_sends_nothing_and_keeps_the_save(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _writer, holder = managers
    ref = _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch)

    def unreadable(*_args, **_kwargs):
        raise TimeoutError("the landed calls could not be checked in time")

    with monkeypatch.context() as patch:
        patch.setattr(writer_lease.IdempotencyStore, "landed", unreadable)
        with pytest.raises(OpError) as refused:
            _redeem(vault, ref)

    assert (refused.value.code, refused.value.details["status"]) == ("MUTATION_BUSY", "retryable")
    assert _times_written(vault) == 1
    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)
    assert _redeem(vault, ref)["outcome"] == "already_applied"


@pytest.mark.parametrize("send", [{"scope": "principal:session-b"}, {"scope": None}])
def test_a_kept_save_stays_open_without_the_claim_of_its_own_call(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch, send: dict,
) -> None:
    """Another caller's identical save, or one that took no claim, proves nothing about the caller's own call."""
    writer, holder = managers
    _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch, **send)

    assert write_intake_sweep.sweep(vault, writer) == 0

    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)


def test_a_save_refused_again_after_an_identical_one_landed_stays_open(
    vault: Path, managers, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The person may add the same observation again later. An earlier landing never closes that later refusal."""
    writer, holder = managers
    ref = _refused(vault, holder)
    _landed_without_settling(vault, monkeypatch)
    landed_at = writer.idempotency.clock()
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET updated_at = ?", (landed_at + 1,))  # the later refusal of the same call

    assert write_intake_sweep.sweep(vault, writer) == 0

    assert (_row(vault)["state"], _row(vault)["arguments"] is not None) == (kept.KEPT, True)
    assert _redeem(vault, ref)["redeemed"]["state"] == write_intake.APPLIED
    assert _times_written(vault) == 2
