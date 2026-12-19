"""Only the person settles or dismisses a kept save; an agent prepares the decision.

OpenSpec keep-every-write-attempt, decision 12 (tasks 6.3 and 6.5).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from test_write_intake import _remember_kwargs, _send
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_intake_notice import _keep_as, _login, _notice_for
from test_write_intake_notice import (
    signed_logins as signed_logins,  # noqa: F401 - the fixture, by name
)
from test_write_intake_redeem import _kept_remember
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    cloud_cell,
    write_intake,
    write_intake_access,
    write_intake_redeem,
    write_intake_settle,
)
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

    prepared = _prepare(vault, ref, "settle", "not_landed")

    assert prepared["prepared"]["command"] == f"evermatter intake settle {ref} --not-landed"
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


# --------------------------------------------------------------------------- the agent's own settlements
# OpenSpec settle-unknown-save-outcomes, task 5.2: `landed` and `superseded` complete in the agent's call.


def _unknown_records_edit(vault: Path, who, *, versioned: bool) -> tuple[str, dict]:
    """A Records status edit of `who` whose outcome nobody knows, kept by the seam as an interactive save keeps it.

    A `versioned` edit states the entry's version, so its target cannot have changed after it; one by key alone may
    have. Returns the kept reference and the call, unchanged, for an identical call.
    """
    from test_write_intake import _ledger_declaring_a_status, _record_a_draft_entry, _status_call

    collection = _ledger_declaring_a_status(vault)
    guards, _row_id = _record_a_draft_entry(vault, collection)
    # An edit by key alone names the row's key in `item_id` and sends no version guard.
    target = guards if versioned else {"item_id": guards["item_key"]}
    call = _status_call(collection, "update", "published", **target)
    unknown = OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                      details={"status": "uncertain", "committed": None})
    with request_scope(who):
        error = kept.keep_exit(vault, _command("record_memory"), call, unknown)
    return error.kept["ref"], call


def _state(vault: Path, ref: str) -> dict:
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT state, error_code, arguments IS NOT NULL AS holds, superseded_at, finished_at, "
                           "read_first, outcome FROM intake WHERE id = ?", (intake_id,)).fetchone()
    return {**dict(row), "outcome": json.loads(row["outcome"] or "{}")}


def _queued_unknown_edit(vault: Path, holder, monkeypatch, who) -> str:
    """A queued `edit_memory` of `who` whose replay ends outcome unknown and writes nothing."""
    from test_write_intake import _Hold, _wait_for_state

    real = write_intake.invoke_in_background

    def lost(principal, descriptor, command, *args, **kwargs):
        if command.name == "edit_memory":
            raise OpError("MUTATION_OUTCOME_UNKNOWN", "the store lost its answer",
                          details={"status": "unknown", "committed": None})
        return real(principal, descriptor, command, *args, **kwargs)

    monkeypatch.setattr(write_intake, "invoke_in_background", lost)
    with _Hold(holder, vault):
        ref = _send(_command("edit_memory"), vault, _EDIT, principal=who)["queued_write"]["ref"]
    _wait_for_state(vault, ref, "failed")
    monkeypatch.setattr(write_intake, "invoke_in_background", real)
    return ref


_PAGE = "Knowledge Base/Notes/Insights/autovacuum-thresholds-prevent-table-bloat.md"
_EDIT = {"path": _PAGE, "why": "a source corrected the threshold",
         "operation": {"kind": "replace_string", "old_string": "lose index-scan performance",
                       "new_string": "lose index-scan speed"}}


@pytest.mark.parametrize("held", ["queued", "kept"])
def test_landed_ends_an_unknown_save_applied_and_inferred_in_the_agents_own_call(
    vault: Path, managers, drainer, signed_logins, monkeypatch, held,
) -> None:
    """Defect: an agent that read the target and found the save there could only prepare a link for the person, so the
    save stayed "not confirmed" on every reply until the person acted."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    sender = _login("login-a")
    _writer, holder = managers
    ref = (_queued_unknown_edit(vault, holder, monkeypatch, sender) if held == "queued"
           else _keep_as(vault, sender, "Field notes", unknown=True))
    page = (vault / _PAGE).read_text(encoding="utf-8")
    assert _notice_for(vault, sender) is not None

    with request_scope(sender):
        settled = write_intake_settle.prepare(vault, ref, "settle", "landed", "the note holds the save")

    assert settled["settled"] == {"ref": ref, "outcome": "landed"}
    assert "prepared" not in settled and "for_the_person" not in settled
    row = _state(vault, ref)
    assert (row["state"], row["error_code"], row["outcome"]["inferred"]) == ("applied", None, True)
    assert row["outcome"]["why"] == "the note holds the save" and row["finished_at"] > 1
    assert (vault / _PAGE).read_text(encoding="utf-8") == page
    assert _notice_for(vault, sender) is None


def test_an_already_applied_receipt_stays_with_its_own_login(vault: Path, signed_logins) -> None:
    sender = _login("login-a")
    later = _login("login-b")
    ref = _keep_as(vault, sender, "Field notes", unknown=True)
    with request_scope(sender):
        already = write_intake_settle.prepare(vault, ref, "settle", "landed", "The note holds the save.")
        assert already["settled"] == {"ref": ref, "outcome": "landed"}

    with request_scope(later), pytest.raises(OpError) as hidden:
        write_intake_settle.prepare(vault, ref, "settle", "landed", "The note holds the save.")

    assert hidden.value.code == "QUEUED_WRITE_NOT_FOUND"


@pytest.mark.parametrize("held", ["queued", "kept"])
def test_superseded_closes_a_read_first_save_and_keeps_its_input_for_review(
    vault: Path, managers, drainer, signed_logins, monkeypatch, held,
) -> None:
    """Defect: a save whose target may have changed after it could only be dismissed by the person or sent again, and
    sending it again could overwrite the newer value."""
    sender = _login("login-a")
    _writer, holder = managers
    if held == "queued":
        ref = _queued_unknown_edit(vault, holder, monkeypatch, sender)
    else:
        ref, _call = _unknown_records_edit(vault, sender, versioned=False)
    assert _state(vault, ref)["read_first"] == 1

    with request_scope(sender):
        settled = write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person changed it since")

    assert settled["settled"] == {"ref": ref, "outcome": "superseded"}
    row = _state(vault, ref)
    assert (row["state"], row["error_code"], row["holds"]) == (kept.KEPT, kept.OUTCOME_UNKNOWN, 1)
    assert row["superseded_at"] is not None and row["outcome"]["why"] == "the person changed it since"
    assert _notice_for(vault, sender) is None
    with request_scope(sender):
        again = write_intake_settle.prepare(vault, ref, "settle", "superseded", "Check the earlier decision.")
    assert again["settled"] == settled["settled"]
    with request_scope(sender), pytest.raises(OpError):
        write_intake_redeem.redeem(vault, ref, None)
    assert _state(vault, ref) == row


def test_the_change_asked_for_again_runs_once_its_read_first_save_is_superseded(
    vault: Path, managers, drainer, signed_logins, monkeypatch,
) -> None:
    """Defect: the identical call of a read-first save looped on "Not sent again" with no way through."""
    sender = _login("login-a")
    _writer, holder = managers
    ref = _queued_unknown_edit(vault, holder, monkeypatch, sender)
    with pytest.raises(OpError) as held:
        _send(_command("edit_memory"), vault, _EDIT, principal=sender)
    assert held.value.code == "SAVE_HELD_READ_FIRST"
    assert held.value.as_public_dict()["kept_diagnostics"]["ref"] == ref
    assert "lose index-scan performance" in (vault / _PAGE).read_text(encoding="utf-8")

    with request_scope(sender):
        write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person still wants the wording changed")
    _send(_command("edit_memory"), vault, _EDIT, principal=sender)

    assert (vault / _PAGE).read_text(encoding="utf-8").count("lose index-scan speed") == 1


def test_a_read_first_save_with_an_open_claim_cannot_be_superseded_or_resent(
    vault: Path, managers, drainer, signed_logins, monkeypatch,
) -> None:
    from evermatter import write_intake_unknown

    sender = _login("login-a")
    _writer, holder = managers
    monkeypatch.setattr(write_intake_unknown, "stands", lambda *_args: ("open", None))
    ref = _queued_unknown_edit(vault, holder, monkeypatch, sender)
    original = (vault / _PAGE).read_bytes()

    with request_scope(sender):
        reply = write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person asked again")
    assert reply["state"] == "applying" and "settled" not in reply
    resent = _send(_command("edit_memory"), vault, _EDIT, principal=sender)
    assert resent["state"] == "applying" and resent["committed"] is None
    assert _state(vault, ref)["superseded_at"] is None
    assert (vault / _PAGE).read_bytes() == original


@pytest.mark.parametrize("target_read", ["check", "key"])
def test_a_recovery_read_deadline_leaves_later_queued_saves_running(
    vault: Path, managers, drainer, signed_logins, monkeypatch, target_read,
) -> None:
    from test_write_intake import _Hold, _wait_for_state

    from evermatter import request_budget, write_intake_target

    sender = _login("login-a")
    _writer, holder = managers

    def expired(*_args, **_kwargs):
        raise request_budget.ReadBudgetExhausted()

    with monkeypatch.context() as slow:
        slow.setattr(write_intake_target, target_read, expired)
        ref = _queued_unknown_edit(vault, holder, slow, sender)
    assert _state(vault, ref)["error_code"] == kept.OUTCOME_UNKNOWN

    with _Hold(holder, vault):
        accepted = _send(_command("remember"), vault, _remember_kwargs(vault, 994), principal=sender)
    assert _wait_for_state(vault, accepted["queued_write"]["ref"], "applied")


def test_superseded_classifies_a_kept_edit_that_an_earlier_release_left_unmarked(
    vault: Path, managers, drainer, signed_logins,
) -> None:
    """Defect: a row that an earlier release kept has no read-first mark, and settling it must not guess."""
    sender = _login("login-a")
    ref, _call = _unknown_records_edit(vault, sender, versioned=True)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        conn.execute("UPDATE intake SET read_first = NULL, read_first_at = NULL")  # as the earlier release left it

    with request_scope(sender):
        settled = write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person changed it since")

    # Every update that an earlier release left is read-first: that release marked no later save of its target.
    assert settled["settled"] == {"ref": ref, "outcome": "superseded"}
    row = _state(vault, ref)
    assert (row["read_first"], row["state"]) == (1, kept.KEPT) and row["superseded_at"] is not None


@pytest.mark.parametrize("cloud", [False, True], ids=["personal", "cloud-switch-off"])
def test_superseded_leaves_a_save_that_cannot_be_overwritten_unchanged_and_gives_its_next_step(
    vault: Path, managers, drainer, signed_logins, monkeypatch, cloud,
) -> None:
    """Defect: a save that may simply be missing could be closed as superseded and lost, though its next step is a
    read and the same call again."""
    if cloud:
        monkeypatch.setattr(kept, "person_parts_on", lambda: False)
    sender = _login("login-a")
    ref = _keep_as(vault, sender, "Field notes", unknown=True)
    before = _state(vault, ref)

    with request_scope(sender):
        reply = write_intake_settle.prepare(vault, ref, "settle", "superseded", "the person changed it since")

    # The classification is stored; nothing else changes.
    assert {**_state(vault, ref), "read_first": None} == before
    assert reply["diagnostics"]["code"] == "KEPT_SAVE_NOT_READ_FIRST"
    assert write_intake_settle.unknown_step("Field notes", read_first=False) in reply["user_summary"]
    assert "retry" not in reply and "retry_after_ms" not in json.dumps(reply)


def test_landed_completes_on_a_cloud_cell_whose_person_parts_are_off(
    vault: Path, managers, drainer, signed_logins, monkeypatch,
) -> None:
    """Defect: a Cloud cell refused every settlement, so its agent had no way to close a save it found landed."""
    monkeypatch.setattr(kept, "person_parts_on", lambda: False)
    sender = _login("login-a")
    ref = _keep_as(vault, sender, "Field notes", unknown=True)

    with request_scope(sender):
        settled = write_intake_settle.prepare(vault, ref, "settle", "landed", "the note holds the save")

    assert settled["settled"] == {"ref": ref, "outcome": "landed"}
    assert _state(vault, ref)["state"] == "applied"
