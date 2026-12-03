"""A kept save is sent again once, with the agent's corrections, and its outcome ends its own row.

Redeem is `manage_memory` operation `review.redeem_save` (OpenSpec keep-every-write-attempt,
task 6.1).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from record_fixtures import LEDGER_COLLECTION_PATH, ledger_item, setup_ledger_collection
from test_write_intake import _Hold, _remember_kwargs, _send
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_no_loss import _command, _mcp, _mcp_call

from exomem import write_intake, write_intake_access
from exomem import write_intake_kept as kept
from exomem.cli_ops import OpError
from exomem.governance.principal import local_owner_principal


def _rows(vault: Path) -> list[tuple]:
    """Every intake row: its state, attempts and whether it still holds its arguments."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute(
            "SELECT state, attempt_count, arguments IS NOT NULL FROM intake ORDER BY seq"
        ).fetchall()


def _ledger_entries(vault: Path) -> list[Path]:
    return sorted((vault / LEDGER_COLLECTION_PATH).parent.glob("Entries/*.md"))


def _kept_record(vault: Path, monkeypatch) -> tuple[object, str]:
    """An `add_record` call refused for an unknown option, kept in the form its caller sent."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    sent = {
        "collection": LEDGER_COLLECTION_PATH,
        "item": ledger_item(),
        "why": "record a published entry",
        "options": {"colour": "green"},
    }
    return mcp, _mcp_call(mcp, "add_record", sent)["error"]["kept"]["ref"]


def _redeem(ref: str, overrides: dict) -> dict:
    return {"operation": "review.redeem_save", "arguments": {"ref": ref, "overrides": overrides}}


def test_a_kept_record_redeemed_with_its_fix_is_saved_once_and_closes_its_entry(
    vault: Path, monkeypatch
) -> None:
    """Defect: a kept save had no way back; the agent resent content it may no longer hold."""
    mcp, ref = _kept_record(vault, monkeypatch)

    first = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))
    again = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))

    assert first["redeemed"] == {"ref": ref, "state": "applied"}
    assert again["redeemed"] == first["redeemed"]
    assert len(_ledger_entries(vault)) == 1
    assert _rows(vault) == [("applied", 1, 0)]


def test_a_redeem_refused_again_returns_the_same_entry_to_kept_with_the_new_refusal(
    vault: Path,
    monkeypatch,
) -> None:
    """Defect: a refused redeem could leave a second entry for one save, or lose the first."""
    mcp, ref = _kept_record(vault, monkeypatch)

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": {"shade": "blue"}}))["error"]

    assert "shade" in error["message"]
    assert error["kept"]["ref"] == ref
    assert _ledger_entries(vault) == []
    assert _rows(vault) == [("kept", 2, 1)]


def test_a_busy_redeem_is_refused_kept_and_never_queued_then_lands_once(
    vault: Path, managers, drainer, monkeypatch
) -> None:
    """Defect: a busy redeem queued its merged call, a second copy that could write later."""
    _writer, holder = managers
    # The merged call never queues, so it waits as an unqueued save does: shorten that wait.
    monkeypatch.setenv("EXOMEM_CAPTURE_WAIT_SECONDS", "0.3")
    triage = _command("triage_memory")
    with pytest.raises((OpError, ValueError)) as refused:
        _send(
            _command("remember"),
            vault,
            {**_remember_kwargs(vault, 61), "note_type": "no-such-type"},
        )
    ref = refused.value.kept["ref"]
    redeem = {"ref": ref, "action": "redeem-save", "overrides": {"note_type": None}}

    with _Hold(holder, vault), pytest.raises(OpError) as busy:
        _send(triage, vault, redeem)
    assert busy.value.code == "MUTATION_BUSY"
    assert busy.value.kept["ref"] == ref
    assert _rows(vault) == [("kept", 2, 1)]

    saved = _send(triage, vault, redeem)
    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert _rows(vault) == [("applied", 2, 0)]


def test_an_entry_whose_outcome_nobody_knows_is_not_sent_again(vault: Path) -> None:
    """An append that may have landed would land twice; only the owner can settle it."""
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    unknown = kept.keep(
        vault,
        kept.Attempt(
            command="remember",
            arguments=_remember_kwargs(vault, 62),
            form="leaf",
            principal=principal,
            surface=None,
            scope=write_intake_access.recorded_scope(principal),
            error_code=kept.OUTCOME_UNKNOWN,
            error={"code": kept.OUTCOME_UNKNOWN, "message": "the save may have landed"},
            state=write_intake.FAILED,
            outcome={"outcome_unknown": True},
            ending=True,
        ),
    )

    with pytest.raises(OpError) as refused:
        _send(
            _command("triage_memory"),
            vault,
            {"ref": write_intake.ref_for(unknown.intake_id), "action": "redeem-save"},
        )

    assert refused.value.code == "KEPT_SAVE_NEEDS_OWNER"
    assert _rows(vault) == [("failed", 1, 1)]
