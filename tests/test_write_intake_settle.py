"""Only the person settles or dismisses a kept save; an agent prepares the decision.

OpenSpec keep-every-write-attempt, decision 12 (tasks 6.3 and 6.5).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_write_intake import _remember_kwargs, _send
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake_redeem import _kept_remember
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import cloud_cell, write_intake, write_intake_access, write_intake_settle
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance.principal import local_owner_principal, request_scope

_SERVICE = "https://memory.example.test"


def _unknown_remember(vault: Path, number: int, *, target: tuple | None = (),
                      arguments: dict | None = None) -> str:
    """A `remember` whose outcome nobody knows, kept with its arguments.

    `target` is its target key: () has none, and None reads it from the arguments as a save does.
    `arguments` overrides them so the caller can send the identical call again.
    """
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    unknown = kept.keep(
        vault,
        kept.Attempt(
            command="remember",
            arguments=_remember_kwargs(vault, number) if arguments is None else arguments,
            form="leaf",
            principal=principal,
            surface=None,
            scope=write_intake_access.recorded_scope(principal),
            error_code=kept.OUTCOME_UNKNOWN,
            error={"code": kept.OUTCOME_UNKNOWN, "message": "the save may have landed"},
            state=write_intake.FAILED,
            outcome={"outcome_unknown": True},
            ending=True,
            target=target,
        ),
    )
    return write_intake.ref_for(unknown.intake_id)


def _row(vault: Path) -> tuple:
    """The only row's state, error code, whether it holds its arguments, and its custody mark."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        rows = conn.execute(
            "SELECT state, error_code, arguments IS NOT NULL, kept_custody FROM intake"
        ).fetchall()
    return rows[0] if rows else None


def _prepare(vault: Path, ref: str, decision: str, outcome: str | None = None,
             why: str = "the person asked to check this save") -> dict:
    arguments = {"item_id": ref, "action": decision, "why": why}
    if outcome is not None:
        arguments["outcome"] = outcome
    return _send(_command("triage_memory"), vault, arguments)


def _link(prepared: dict) -> str:
    """The single-use link that the confirmation page receives."""
    (link,) = parse_qs(urlsplit(prepared["prepared"]["confirm_url"]).query)["link"]
    return link


def test_an_agent_prepares_not_landed_and_only_the_persons_confirmation_reopens_the_save(
    vault: Path, monkeypatch
) -> None:
    """Defect: an outcome-unknown save stayed stuck forever, or an agent could reopen it itself
    and write it twice."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    mcp = _mcp(monkeypatch)
    ref = _unknown_remember(vault, 71)

    prepared = _mcp_call(mcp, "decide_review_item", {
        "review_item": ref, "decision": "settle", "outcome": "not_landed",
        "why": "the note is not in the vault",
    })

    assert prepared["prepared"]["confirm_url"].startswith(f"{_SERVICE}/")
    assert prepared["prepared"]["confirm_url"] in prepared["for_the_person"]
    assert _row(vault) == ("failed", kept.OUTCOME_UNKNOWN, 1, 1)

    write_intake_settle.confirm(vault, _link(prepared))

    assert _row(vault) == ("failed", write_intake_settle.NOT_LANDED_CODE, 1, 1)
    redeemed = _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"})
    assert redeemed["redeemed"] == {"ref": ref, "state": "applied"}


def _replace_link(vault: Path, ref: str, first: dict) -> None:
    _prepare(vault, ref, "dismiss", why="the person asked again")  # not a retry of the first


def _use_link(vault: Path, ref: str, first: dict) -> None:
    write_intake_settle.confirm(vault, _link(first))


def _change_row(vault: Path, ref: str, first: dict) -> None:
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET attempt_count = attempt_count + 1")  # sent again, refused


@pytest.mark.parametrize("stale", [_replace_link, _use_link, _change_row])
def test_a_link_that_was_used_replaced_or_outlived_its_row_changes_nothing(
    vault: Path, monkeypatch, stale
) -> None:
    """Defect: an old link completed a decision the person never saw, on a row that had moved on."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref = _kept_remember(vault, 72)
    first = _prepare(vault, ref, "dismiss")
    stale(vault, ref, first)
    before = _row(vault)

    with pytest.raises(OpError) as refused:
        write_intake_settle.confirm(vault, _link(first))

    assert refused.value.code == "CONFIRM_LINK_STALE"
    assert _row(vault) == before


def test_an_expired_link_changes_nothing(vault: Path, monkeypatch) -> None:
    """Defect: a link found in an old chat completed a decision days later."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    monkeypatch.setattr(write_intake_settle, "LINK_SECONDS", -1)
    ref = _kept_remember(vault, 73)
    prepared = _prepare(vault, ref, "dismiss")
    before = _row(vault)

    with pytest.raises(OpError) as refused:
        write_intake_settle.confirm(vault, _link(prepared))

    assert refused.value.code == "CONFIRM_LINK_STALE"
    assert _row(vault) == before


def test_a_confirmed_dismissal_removes_the_kept_save(vault: Path, monkeypatch) -> None:
    """Defect: a kept save the person no longer wanted could never be removed."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref = _kept_remember(vault, 74)
    prepared = _prepare(vault, ref, "dismiss")
    assert _row(vault)[2] == 1  # preparing leaves its arguments

    write_intake_settle.confirm(vault, _link(prepared))

    assert _row(vault) is None


def test_not_landed_keeps_the_row_counted_in_the_kept_caps(vault: Path) -> None:
    """Defect: a settlement that cleared the custody mark let the reopened save escape the caps."""
    ref = _unknown_remember(vault, 75)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        counted = conn.execute("SELECT * FROM intake_kept_totals ORDER BY scope").fetchall()

    write_intake_settle.settle(vault, ref, "not_landed")

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT * FROM intake_kept_totals ORDER BY scope").fetchall() == counted
    assert _row(vault)[3] == 1


@pytest.mark.parametrize(
    ("target", "says"),
    [
        (("Projects/Ledger.md", "row-1"), "this entry closes when it lands."),
        ((), "this entry stays until the owner removes it."),
    ],
)
def test_a_row_without_input_settled_not_landed_asks_for_one_resend(
    vault: Path, target: tuple, says: str
) -> None:
    """Defect: a row whose input was not kept offered a redeem that could only fail."""
    ref = _unknown_remember(vault, 76, target=target)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        # As a full cap writes it: the outcome is recorded, the input is not.
        conn.execute("UPDATE intake SET arguments = NULL, argument_digest = NULL")

    write_intake_settle.settle(vault, ref, "not_landed")

    with pytest.raises(OpError) as refused:
        _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"})
    assert refused.value.code == "KEPT_SAVE_INPUT_MISSING"
    assert refused.value.message == f"Input not kept. Send the save again once; {says}"
    with request_scope(local_owner_principal(surface="mcp")):
        block = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})
    (save,) = block["unsettled_writes"]["saves"]
    assert "redeem" not in save
    assert save["resend"] == refused.value.message


def test_settling_a_save_whose_outcome_is_known_is_refused(vault: Path, monkeypatch) -> None:
    """Defect: an agent could have a refused save marked landed, closing a save that never ran."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref = _kept_remember(vault, 77)

    with pytest.raises(OpError) as refused:
        _prepare(vault, ref, "settle", "landed")

    assert refused.value.code == "KEPT_SAVE_NOT_UNKNOWN"


def test_without_a_confirmation_page_the_person_gets_the_local_command(vault: Path) -> None:
    """Defect: a reply without a service address gave a link nobody could open."""
    ref = _unknown_remember(vault, 78)

    prepared = _prepare(vault, ref, "settle", "landed")

    assert prepared["prepared"]["command"] == f"evermatter intake settle {ref} --landed"
    assert prepared["prepared"]["command"] in prepared["for_the_person"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT prepared_decision FROM intake").fetchone() == (None,)


def test_a_cloud_cell_refuses_to_prepare(vault: Path, monkeypatch) -> None:
    """Defect: a Cloud reply promised a confirmation that no Cloud surface can take yet."""
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref = _unknown_remember(vault, 79)

    with pytest.raises(OpError) as refused:
        _prepare(vault, ref, "settle", "not_landed")

    assert refused.value.code == "KEPT_DECISION_UNAVAILABLE"
    assert "evermatter" not in refused.value.message + refused.value.remediation


def test_the_owner_dismisses_a_kept_save_on_the_vaults_host(vault: Path) -> None:
    """Defect: `evermatter intake dismiss` refused every kept save; only a failed one could go."""
    ref = _kept_remember(vault, 80)

    write_intake.dismiss(vault, ref)

    assert _row(vault) is None


def test_the_owner_settles_a_save_as_landed_on_the_vaults_host(vault: Path) -> None:
    """Defect: a local install had no way to close a save the owner found saved."""
    from evermatter.__main__ import _intake_main

    ref = _unknown_remember(vault, 81)

    assert _intake_main(["--vault", str(vault), "settle", ref, "--landed"]) == 0

    assert _row(vault) == ("applied", None, 0, 1)
