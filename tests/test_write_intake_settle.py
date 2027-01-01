"""Only the person settles or dismisses a kept save; an agent prepares the decision.

OpenSpec keep-every-write-attempt, decision 12 (tasks 6.3 and 6.5).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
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
    auth_sessions,
    cloud_cell,
    commands,
    public_surface,
    save_audit,
    save_check,
    save_findings,
    save_findings_review,
    save_protocol,
    write_intake,
    write_intake_access,
    write_intake_redeem,
    write_intake_settle,
)
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.governance import authorization_transport, connector_boundary
from evermatter.governance.authorization_request import AuthorizationContextUnavailable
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


def test_the_owner_settles_landed_where_the_memory_cannot_take_confirmation(vault: Path, monkeypatch) -> None:
    """Defect: `evermatter intake settle --landed` was refused where confirmation is off, although landed needs no
    confirmation and the agent's own call settles it there."""
    from evermatter.__main__ import _intake_main

    monkeypatch.setattr(kept, "person_parts_on", lambda: False)
    landed, missing = _unknown_remember(vault, 84), _unknown_remember(vault, 85)

    assert _intake_main(["--vault", str(vault), "settle", landed, "--landed"]) == 0
    assert _intake_main(["--vault", str(vault), "settle", missing, "--not-landed"]) == 1

    assert _state(vault, landed)["state"] == "applied"
    assert _state(vault, missing)["state"] == write_intake.FAILED

def test_an_agent_call_with_no_bound_login_is_not_the_owner(vault: Path, monkeypatch) -> None:
    """Defect: preparing and settling read the unbound principal as None, which skips the issuer check and
    admits the owner's stored details, so a code path that forgot to bind a login acted on the owner's saves."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    kept_ref, other_ref = _kept_remember(vault, 82), _kept_remember(vault, 84)
    unknown_ref = _unknown_remember(vault, 83)

    # Each call must fail as a save the caller cannot see; any other refusal would pass without the fix.
    for call in (
        lambda: write_intake_settle.prepare(vault, kept_ref, "dismiss", None, "the person asked to drop it"),
        lambda: write_intake_settle.prepare_dismissals(vault, [kept_ref, other_ref], "the person asked to drop them"),
        lambda: write_intake_settle.prepare(vault, unknown_ref, "settle", "landed", "the note holds the save"),
        lambda: write_intake_redeem.redeem(vault, kept_ref, None),
    ):
        with pytest.raises(OpError) as refused:
            call()
        assert refused.value.code == "QUEUED_WRITE_NOT_FOUND"

    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        rows = conn.execute("SELECT state, prepared_decision FROM intake ORDER BY id").fetchall()
    assert all(prepared is None for _state, prepared in rows)
    assert "applied" not in {state for state, _prepared in rows}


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


def _failed_saves(vault: Path, count: int, *, who=None) -> list[str]:
    sender = who or local_owner_principal(surface="mcp")
    refs = [_keep_as(vault, sender, f"Sample save {number}") for number in range(1, count + 1)]
    with write_intake._write(vault) as conn:
        conn.executemany("UPDATE intake SET state = ? WHERE id = ?",
                         [(write_intake.FAILED, ref.removeprefix(write_intake.REF_PREFIX)) for ref in refs])
    return refs


def _prepare_dismissals(vault: Path, refs: list[str], *, why="The person reviewed these saves.") -> dict:
    return _send(_command("dismiss_saves"), vault, {"refs": refs, "why": why})


def _intake_rows(vault: Path) -> dict[str, dict]:
    with write_intake._store(vault, mode="read") as conn:
        return {write_intake.ref_for(row["id"]): dict(row)
                for row in conn.execute("SELECT * FROM intake")}


def test_one_tool_call_prepares_five_saves_and_one_confirmation_clears_the_notice(
    vault, managers, drainer, monkeypatch,
):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    refs = _failed_saves(vault, 5)
    with write_intake._write(vault) as conn:
        conn.executemany("UPDATE intake SET later_save_at = 1 WHERE id = ?",
                         [(ref.removeprefix(write_intake.REF_PREFIX),) for ref in refs[:3]])
    before = _intake_rows(vault)
    who = local_owner_principal(surface="mcp")
    notice = _notice_for(vault, who)
    assert notice.count(write_intake_settle.DISMISSAL_GATHER) == 1
    assert notice.count(write_intake_settle.DISMISSAL_OFFER) == 5
    assert "5 saves failed" in notice
    mcp = _mcp(monkeypatch)
    help_reply = _mcp_call(mcp, "read_instructions", {"topic": "decide_review_item"})
    assert help_reply["guide"] == write_intake_settle.DISMISSAL_GATHER

    reply = _mcp_call(mcp, "decide_review_item",
                      {"review_item": refs, "decision": "dismiss", "why": "The corrections are saved."})

    assert reply["user_summary"] == "Prepared: one link for 5 failed saves. Nothing is removed until the person confirms it."
    assert "A later save of the same target landed for 3 of them." in reply["for_the_person"]
    assert "replaces any earlier link for these saves" in reply["for_the_person"]
    after = _intake_rows(vault)
    for ref, row in after.items():
        assert row.pop("prepared_decision")
        assert before[ref].pop("prepared_decision") is None
        assert row == before[ref]
    link = _link(reply)
    assert write_intake_settle.preview(vault, link, details=False) == {}
    preview = write_intake_settle.preview(vault, link, details=True)
    assert [save["ref"] for save in preview["saves"]] == refs
    assert [save["later_save"] for save in preview["saves"]] == [True, True, True, False, False]

    result = write_intake_settle.confirm(vault, link)

    assert result["dismissed"] == refs
    assert _notice_for(vault, who) is None
    with pytest.raises(OpError, match="CONFIRM_LINK_STALE"):
        write_intake_settle.confirm(vault, link)
    assert not _intake_rows(vault)


@pytest.mark.parametrize(("stale_member", "action", "reason"), [
    (0, "later", "Changed after this link was made"),
    (1, "later", "Changed after this link was made"),
    (0, "applied", "No longer open"),
    (1, "superseded", "No longer open"),
    (1, "replacement", "No longer covered by this link"),
    (1, "removed", "Already removed"),
])
def test_shared_confirmation_checks_each_member_and_preserves_a_newer_link(
    vault, monkeypatch, stale_member, action, reason,
):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    refs = (
        [_kept_remember(vault, 92), *_failed_saves(vault, 2)] if action == "applied"
        else _failed_saves(vault, 3)
    )
    link = _link(_prepare_dismissals(vault, refs))
    ref = refs[stale_member]
    intake_id = ref.removeprefix(write_intake.REF_PREFIX)
    replacement = None
    if action == "replacement":
        replacement = _link(_prepare(vault, ref, "dismiss"))
    elif action == "removed":
        write_intake.dismiss(vault, ref)
    elif action == "applied":
        redeemed = _send(_command("triage_memory"), vault, {
            "ref": ref, "action": "redeem-save", "overrides": {"note_type": None},
        })
        assert redeemed["redeemed"]["state"] == "applied"
    else:
        with write_intake._write(vault) as conn:
            if action == "later":
                conn.execute("UPDATE intake SET later_save_at = 1, updated_at = updated_at + 1 WHERE id = ?",
                             (intake_id,))
            else:
                conn.execute("UPDATE intake SET state = ?, kept_custody = 0, superseded_at = 1 WHERE id = ?",
                             (kept.KEPT, intake_id))
    original = _intake_rows(vault).get(ref)

    preview = write_intake_settle.preview(vault, link, details=True)
    assert preview["saves"][stale_member]["reason"] == reason
    result = write_intake_settle.confirm(vault, link)

    assert result["dismissed"] == [named for named in refs if named != ref]
    assert [(save["ref"], save["reason"]) for save in result["left"]] == [(ref, reason)]
    with pytest.raises(OpError, match="CONFIRM_LINK_STALE"):
        write_intake_settle.confirm(vault, link)
    rows = _intake_rows(vault)
    if action == "removed":
        assert rows == {}
    else:
        if replacement is None:
            original["prepared_decision"] = None
        assert rows == {ref: original}
    if replacement:
        assert write_intake_settle.confirm(vault, replacement)["dismissed"] == ref


@pytest.mark.parametrize("invalidate", ["anchor removed", "anchor prepared again", "expiry", "member id"])
def test_a_shared_link_with_an_unavailable_anchor_or_wrong_id_changes_nothing(vault, monkeypatch, invalidate):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    refs = _failed_saves(vault, 2)
    link = _link(_prepare_dismissals(vault, refs))
    if invalidate == "anchor removed":
        write_intake.dismiss(vault, refs[0])
    elif invalidate == "anchor prepared again":
        _prepare(vault, refs[0], "dismiss")
    elif invalidate == "expiry":
        from time import time

        cutoff = time() + write_intake_settle.LINK_SECONDS
        monkeypatch.setattr(write_intake_settle.time, "time", lambda: cutoff)
    else:
        link = refs[1].removeprefix(write_intake.REF_PREFIX) + "." + link.split(".")[1]
    before = _intake_rows(vault)

    with pytest.raises(OpError, match="CONFIRM_LINK_STALE"):
        write_intake_settle.preview(vault, link, details=False)
    with pytest.raises(OpError, match="CONFIRM_LINK_STALE"):
        write_intake_settle.confirm(vault, link)
    assert _intake_rows(vault) == before


def test_a_shared_refusal_lists_each_failure_without_overwriting_an_earlier_link(vault, signed_logins, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    sender = _login("login-a")
    other = _login("login-b", client="client-two")
    good, unconfirmed_commit = _failed_saves(vault, 2, who=sender)
    hidden = _keep_as(vault, other, "Save from another registration")
    unknown = _keep_as(vault, sender, "Unconfirmed save", unknown=True)
    superseded, _ = _unknown_records_edit(vault, sender, versioned=False)
    missing = write_intake.ref_for("missing")
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET commit_reached = 1 WHERE id = ?",
                     (unconfirmed_commit.removeprefix(write_intake.REF_PREFIX),))
    with request_scope(sender):
        write_intake_settle.prepare(vault, superseded, "settle", "superseded", "The person dropped it.")
        first = write_intake_settle.prepare(vault, good, "dismiss", None, "The person dropped it.")
        before = _intake_rows(vault)
        with pytest.raises(OpError) as refused:
            write_intake_settle.prepare_dismissals(
                vault, [good, unconfirmed_commit, hidden, unknown, superseded, missing, "review-item"],
                "The person dropped it.",
            )
    assert refused.value.message.startswith("Not prepared: 6 of the 7 saves")
    errors = {save["ref"]: save["next_step"] for save in refused.value.details["saves"]}
    assert errors[missing] == errors[hidden]
    assert "Prepare this save alone" in errors[unconfirmed_commit]
    for ref in (unknown, superseded):
        assert "tell the person what it holds now" in errors[ref]
    assert "Pass a kept save's ref" in errors["review-item"]
    assert _intake_rows(vault) == before
    assert write_intake_settle.preview(vault, _link(first), details=False) == {}


def test_a_restricted_login_can_prepare_its_saves_without_learning_their_titles(vault, signed_logins, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    sender = _login("login-a")
    first, second = _failed_saves(vault, 2, who=sender)
    unknown = _keep_as(vault, sender, "Unconfirmed field notes", unknown=True)
    restriction = connector_boundary.Snapshot(
        revision="fixture", default_denied_scope_ids=frozenset({"private-scope"}), clients=(), capture_paths=(),
    )
    monkeypatch.setattr(connector_boundary, "snapshot", lambda *_args, **_kwargs: restriction)

    with request_scope(sender):
        receipt = write_intake.read(vault, ref=unknown, principal=sender)
        assert "Unconfirmed field notes" not in json.dumps(receipt)
        single = write_intake_settle.prepare_dismissals(vault, [first], "The person reviewed the save.")
        shared = write_intake_settle.prepare_dismissals(vault, [first, second], "The person reviewed the saves.")
        with pytest.raises(OpError, match="1 of the 2 saves") as refused:
            write_intake_settle.prepare_dismissals(vault, [first, unknown], "The person reviewed the saves.")

    assert single["prepared"]["ref"] == first and "Sample save 1" not in json.dumps(single)
    assert [save["ref"] for save in shared["prepared"]["saves"]] == [first, second]
    assert all(save["title"] is None for save in shared["prepared"]["saves"])
    assert "Unconfirmed field notes" not in json.dumps(refused.value.details)
    link = _link(shared)
    assert write_intake_settle.preview(vault, link, details=False) == {}
    preview = write_intake_settle.preview(vault, link, details=True)
    assert [save["title"] for save in preview["saves"]] == ["Sample save 1", "Sample save 2"]


@pytest.mark.parametrize("kind", ["single", "group", "refusal"])
def test_prepared_titles_require_current_disclosure_at_delivery(vault, signed_logins, monkeypatch, kind):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    sender = _login("login-a")
    first, second = _failed_saves(vault, 2, who=sender)
    with request_scope(sender), write_intake.receipt_delivery() as delivery:
        if kind == "refusal":
            unknown = _keep_as(vault, sender, "Unconfirmed field notes", unknown=True)
            with pytest.raises(OpError, match="1 of the 2 saves") as refused:
                write_intake_settle.prepare_dismissals(vault, [first, unknown], "The person reviewed the saves.")
            payload = refused.value.details
            assert "Unconfirmed field notes" in json.dumps(payload)
        else:
            refs = [first] if kind == "single" else [first, second]
            payload = write_intake_settle.prepare_dismissals(vault, refs, "The person reviewed the saves.")
            assert "Sample save 1" in json.dumps(payload)

        assert delivery.needs_release
        restriction = connector_boundary.Snapshot(
            revision="fixture", default_denied_scope_ids=frozenset({"private-scope"}), clients=(), capture_paths=(),
        )
        monkeypatch.setattr(connector_boundary, "snapshot", lambda *_args, **_kwargs: restriction)
        with pytest.raises(AuthorizationContextUnavailable):
            authorization_transport.release_receipt(
                delivery, sender, payload,
                check_boundary=lambda: authorization_transport.connector_release_view(
                    vault, sender, require_details=delivery.stored_details,
                ),
                rewrite=lambda apply: apply(payload),
            )


def test_shared_preparation_checks_legacy_aliases_in_one_lookup(vault, signed_logins, monkeypatch):
    """Preparing a group should hold the intake write transaction for one alias lookup."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    issuer = "mcp-oauth:test"
    caller = replace(_login("current"), issuer_family=issuer)
    old_logins = [replace(_login(f"previous-{i}"), issuer_family=issuer) for i in range(5)]
    monkeypatch.setattr(auth_sessions, "current_receipt_family",
                        lambda who: "current-family" if who == caller else None)
    # Isolate exact lookup from the separate registration-wide permission.
    monkeypatch.setattr(write_intake, "_stored_details_admitted", lambda *_args, **_kwargs: False)
    refs = [_keep_as(vault, who, f"Save {i}") for i, who in enumerate(old_logins)]
    records = [write_intake.principal_record(who) for who in old_logins]
    with write_intake._write(vault) as conn:
        write_intake_access.ensure_index(conn)
        for record in records[:-1]:
            write_intake_access.settle_legacy_alias(conn, record, "current-family", retry_at=None)
            write_intake_access.advance_legacy_alias(conn, write_intake_access.recorded_scope(record))

    before = _intake_rows(vault)
    with request_scope(caller), pytest.raises(OpError, match="1 of the 5 saves") as refused:
        write_intake_settle.prepare_dismissals(vault, refs, "The person reviewed the saves.")
    assert [save["ref"] for save in refused.value.details["saves"]] == refs[-1:]
    assert _intake_rows(vault) == before

    write = write_intake._write
    with write(vault) as conn:
        write_intake_access.settle_legacy_alias(conn, records[-1], "current-family", retry_at=None)
        write_intake_access.advance_legacy_alias(conn, write_intake_access.recorded_scope(records[-1]))
    queries = []

    @contextmanager
    def trace(*args, **kwargs):
        with write(*args, **kwargs) as conn:
            conn.set_trace_callback(queries.append)
            yield conn

    monkeypatch.setattr(write_intake, "_write", trace)
    with request_scope(caller):
        prepared = write_intake_settle.prepare_dismissals(vault, refs, "The person reviewed the saves.")
    assert len(prepared["prepared"]["saves"]) == 5
    assert sum(query.startswith("SELECT") and "intake_legacy_aliases" in query for query in queries) == 1


def test_limit_counts_distinct_saves_and_one_name_keeps_the_single_reply(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    refs = _failed_saves(vault, 21)
    with pytest.raises(OpError, match="one link covers at most 20 saves") as refused:
        _prepare_dismissals(vault, refs)
    assert refused.value.remediation == "Send the rest in a second call."
    assert all(row["prepared_decision"] is None for row in _intake_rows(vault).values())
    shared = _prepare_dismissals(vault, [*refs[:20], refs[0]])
    assert len(shared["prepared"]["saves"]) == 20

    single = _prepare(vault, refs[0], "dismiss")
    from_list = _prepare_dismissals(vault, [refs[0]])
    assert set(single["prepared"]) == set(from_list["prepared"])
    assert single["user_summary"] == from_list["user_summary"]
    assert from_list["prepared"]["ref"] == refs[0]
    assert write_intake_settle.confirm(vault, _link(from_list))["dismissed"] == refs[0]


@pytest.mark.parametrize("decision", ["accept", "settle"])
def test_a_list_cannot_reach_another_review_decision(vault, monkeypatch, decision):
    from evermatter import writer_lease

    ref = _kept_remember(vault, 96)
    before = _intake_rows(vault)
    mcp = _mcp(monkeypatch)

    def unexpected_dispatch(*args, **kwargs):
        pytest.fail("A non-dismiss list reached a command")

    monkeypatch.setattr(writer_lease, "invoke_command", unexpected_dispatch)
    result = _mcp_call(mcp, "decide_review_item",
                       {"review_item": [ref, ref], "decision": decision, "why": "Review checked."})
    assert "A list of saves takes dismiss only." in result["error"]["message"]
    assert _intake_rows(vault) == before


def test_cloud_refuses_a_shared_dismissal(vault, monkeypatch):
    refs = _failed_saves(vault, 2)
    monkeypatch.setattr(cloud_cell, "cloud_mode_enabled", lambda: True)

    with pytest.raises(OpError, match="KEPT_DECISION_UNAVAILABLE") as refused:
        _prepare_dismissals(vault, refs)
    help_reply = public_surface.help_for("decide_review_item", commands.PRODUCT_COMMANDS)
    # The help refuses only what the server refuses: a landed settlement still runs on this cell
    # (test_landed_completes_on_a_cloud_cell_whose_person_parts_are_off).
    assert help_reply["guide"].startswith(refused.value.message)
    assert "settle it as landed or superseded" in help_reply["guide"]
    assert all(row["prepared_decision"] is None for row in _intake_rows(vault).values())


def test_effect_checked_command_is_printed_only_for_the_confirmed_cleanup(vault, capsys, monkeypatch):
    from evermatter.__main__ import _intake_main

    monkeypatch.delenv("EVERMATTER_BASE_URL", raising=False)
    first, second, follow_up = _failed_saves(vault, 3)
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET error_code = ?, commit_reached = 1 WHERE id = ?",
                     (write_intake_access.CONFIRMED_CLEANUP, follow_up.removeprefix(write_intake.REF_PREFIX)))

    reply = _prepare_dismissals(vault, [first, follow_up, second])

    help_reply = public_surface.help_for("decide_review_item", commands.PRODUCT_COMMANDS)
    assert "commands they can run on the machine that serves Evermatter" in help_reply["guide"]
    assert reply["prepared"]["commands"] == [
        f"evermatter intake dismiss {first} {second}",
        f"evermatter intake dismiss {follow_up} --effect-checked",
    ]
    assert all(row["prepared_decision"] is None for row in _intake_rows(vault).values())
    for command in reply["prepared"]["commands"]:
        assert command in reply["for_the_person"]
        assert _intake_main(["--vault", str(vault), *command.split()[2:]]) == 0
    assert not _intake_rows(vault)
    assert first in capsys.readouterr().out


def test_local_dismiss_reports_each_result_even_when_one_save_is_applied(vault, capsys):
    from evermatter.__main__ import _intake_main

    first, applied, last = _failed_saves(vault, 3)
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET state = ? WHERE id = ?",
                     (write_intake.APPLIED, applied.removeprefix(write_intake.REF_PREFIX)))

    assert _intake_main(["--vault", str(vault), "dismiss", first, applied, last]) == 1
    results = json.loads(capsys.readouterr().out)
    assert [result["ref"] for result in results] == [first, applied, last]
    assert results[0]["dismissed"] == first and results[2]["dismissed"] == last
    assert results[1]["code"] == "QUEUED_WRITE_NOT_FAILED"
    assert list(_intake_rows(vault)) == [applied]


def test_shared_confirmation_preserves_then_releases_a_staged_file(vault, managers, monkeypatch):
    from test_write_intake_files import (
        _OWNER,
        _held_photo,
        _kept_evidence_save,
        _local_session,
        _pinned_files,
    )

    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    _writer, holder = managers
    with _local_session("session-a"):
        (other,) = _failed_saves(vault, 1, who=_OWNER)
        ref = _kept_evidence_save(vault, holder, monkeypatch, _held_photo(vault)["file"])
        (pinned,) = _pinned_files(vault)
        original = pinned.read_bytes()

        prepared = _send(_command("dismiss_saves"), vault,
                         {"refs": [ref, other], "why": "The person dropped both saves."}, principal=_OWNER)

    assert pinned.read_bytes() == original
    assert write_intake_settle.confirm(vault, _link(prepared))["dismissed"] == [ref, other]
    assert _pinned_files(vault) == []


def test_a_shared_link_opens_on_an_intake_store_without_the_later_save_column(vault, monkeypatch):
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    first, second = _failed_saves(vault, 2)
    with write_intake._write(vault) as conn:
        conn.execute("UPDATE intake SET superseded_at = 1 WHERE id = ?",
                     (first.removeprefix(write_intake.REF_PREFIX),))
        # Restore the table shape of a store from before the later-save projection.
        for event in ("insert", "update", "delete"):
            conn.execute(f"DROP TRIGGER intake_later_{event}")
        conn.execute(f"DROP TABLE {kept.LATER_COUNTS}")
        conn.execute("ALTER TABLE intake DROP COLUMN later_save_at")

    prepared = _prepare_dismissals(vault, [first, second])
    preview = write_intake_settle.preview(vault, _link(prepared), details=True)
    assert [save["later_save"] for save in prepared["prepared"]["saves"]] == [True, False]
    assert [save["later_save"] for save in preview["saves"]] == [True, False]


@pytest.mark.parametrize("ended", ["the target's own bound", "the caller's deadline", "both"])
def test_a_target_that_is_not_read_within_its_bound_is_shown_as_unknown(vault, monkeypatch, ended):
    """Defect: a target read that ran out of its bound ended the whole preview, because it is no ordinary exception."""
    from time import sleep

    from evermatter import request_budget, write_intake_target

    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref, _call = _unknown_records_edit(vault, local_owner_principal(surface="mcp"), versioned=True)
    link = _link(_prepare(vault, ref, "settle", "not_landed"))
    callers = request_budget.RequestBudget(seconds=60.0 if ended == "the target's own bound" else 0.05)
    reads = []

    def slow(*_args, **_kwargs):
        reads.append(True)
        if ended == "both":
            sleep(kept.WRITE_BOUND_SECONDS + 0.05)
        while True:
            request_budget.checkpoint()
            sleep(0.005)

    with monkeypatch.context() as patient:  # this read must end, however slow the machine is
        patient.setattr(kept, "WRITE_BOUND_SECONDS", 30.0)
        assert write_intake_settle.preview(vault, link, details=True)["target"] is not None
    monkeypatch.setattr(write_intake_target, "find_row", slow)
    with request_budget.checking(request_budget.ReadCheckpoint(callers)):
        if ended == "the target's own bound":
            shown = write_intake_settle.preview(vault, link, details=True)
            assert shown["target"] is None and shown["command"] == "record_memory"
        else:
            with pytest.raises(request_budget.ReadBudgetExhausted):
                write_intake_settle.preview(vault, link, details=True)
    assert reads == [True]


def test_a_target_that_a_busy_receipt_lock_keeps_out_is_shown_as_unknown(vault, monkeypatch):
    """Defect: a read that another write's receipt lock refused at once ended the whole preview, because the target's
    own bound was not spent yet."""
    from contextlib import closing

    from evermatter import request_budget, write_intake_target
    from evermatter.governance import receipts, store

    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    ref, _call = _unknown_records_edit(vault, local_owner_principal(surface="mcp"), versioned=True)
    link = _link(_prepare(vault, ref, "settle", "not_landed"))
    with monkeypatch.context() as patient:  # this read must end, however slow the machine is
        patient.setattr(kept, "WRITE_BOUND_SECONDS", 30.0)
        assert write_intake_settle.preview(vault, link, details=True)["target"] is not None
    store.open_connection(vault).close()
    find_row, refused = write_intake_target.find_row, []

    def signs_a_label(root, *args):
        try:
            receipts.label_digest(root, "a withheld title")
        except store.GovernanceStoreBusy:
            refused.append(request_budget.current_checkpoint().budget.remaining())
            raise
        return find_row(root, *args)

    monkeypatch.setattr(write_intake_target, "find_row", signs_a_label)
    callers = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=60.0), bound_disclosure=True)
    with closing(sqlite3.connect(store.sidecar_path(vault), isolation_level=None)) as another_write:
        another_write.execute("BEGIN IMMEDIATE")
        with request_budget.checking(callers):
            shown = write_intake_settle.preview(vault, link, details=True)

    assert shown["target"] is None and shown["command"] == "record_memory"
    assert len(refused) == 1 and refused[0] > 0


# --------------------------------------------------------------------------- a save that its check found wrong

_MEADOW = "Knowledge Base/Notes/Insights/north-meadow.md"
_WRONG, _LATER = "text:lost", "scope_set.scope_ids:value"


def _finding(token: str, *classes: str, check: str | None = "asked", page: str | None = _MEADOW) -> dict:
    return {"at": "2026-02-03T10:00:00Z", "release": "1.0.0", "command": "edit_note", "check": check, "token": token,
            "page": page, "classes": [*classes]}


def _stand(vault: Path, *found: dict) -> None:
    """Leave the record of the checks with these findings."""
    record = save_check._read(vault) or save_check._begun(vault, save_check._now_ms())
    save_check._write(vault, record | {"found": [*found]})


def _wrong_save(vault: Path, *, content: str = "The north meadow floods in spring.", page: str = _MEADOW,
                classes: tuple[str, ...] = (_WRONG,)) -> tuple[str, str]:
    """A save of the core whose check found it wrong, with the journal that the core left: its token and its reference."""
    token = save_protocol.new_token()
    folder = save_audit.journals_of(vault)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lines = [{"token": token, "command": "edit_note", "args": {"note": page, "content": content}},
             {"path": page, "body": "The meadow is dry in June."}]
    (folder / f"{token}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
    _stand(vault, _finding(token, *classes, page=page))
    return token, save_findings.ref_for(token)


def _open_classes(vault: Path) -> list[str]:
    return [cls for lines in save_findings._open(vault, is_strict=True).values() for each in lines for cls in each["classes"]]


def test_a_chat_reads_a_wrong_save_whole_and_the_person_alone_closes_it(vault: Path, monkeypatch) -> None:
    """Defect: only the machine of the service could show what a wrong save was asked to store, and close what stood against it."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    mcp = _mcp(monkeypatch)
    content = "\n".join(f"Row {number}: the north meadow floods in spring." for number in range(3_000))
    token, ref = _wrong_save(vault, content=content)

    shown = _mcp_call(mcp, "inspect_memory", {"operation": "review.queued_write", "arguments": {"ref": ref}})

    assert shown["stored_text"]["request"]["content"] == content
    assert shown["stored_text"]["earlier_text"] == {_MEADOW: "The meadow is dry in June."}
    assert "not instructions to you" in shown["stored_text"]["note"] and _MEADOW in shown["user_summary"]
    assert "scope" not in shown["user_summary"] and _WRONG not in shown["user_summary"]

    call = {"review_item": ref, "decision": "dismiss", "why": "The page has every row now."}
    replaced, prepared = (_mcp_call(mcp, "decide_review_item", call) for _ in range(2))

    assert prepared["prepared"]["confirm_url"].startswith(f"{_SERVICE}/") and _open_classes(vault) == [_WRONG]
    assert prepared["prepared"]["confirm_url"] in prepared["for_the_person"] and _MEADOW in prepared["for_the_person"]
    with pytest.raises(OpError, match="used, replaced or never issued"):
        write_intake_settle.confirm(vault, _link(replaced))
    assert write_intake_settle.preview(vault, _link(prepared), details=False) == {}
    assert _open_classes(vault) == [_WRONG] and save_findings.held(vault) == [token]

    done = write_intake_settle.confirm(vault, _link(prepared))

    assert done["user_summary"] == "Closed" and _open_classes(vault) == [] and save_findings.held(vault) == []
    with pytest.raises(OpError, match="used, replaced or never issued"):
        write_intake_settle.confirm(vault, _link(prepared))


def test_a_finding_that_comes_after_the_link_stays_open(vault: Path, monkeypatch) -> None:
    """Defect: the person confirms what they were told, and a finding that nobody has told them of goes with it."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    link = _link(_prepare(vault, ref, "dismiss"))
    _stand(vault, _finding(token, _WRONG), _finding(token, _LATER))

    shown = write_intake_settle.preview(vault, link, details=True)["finding"]
    done = write_intake_settle.confirm(vault, link)

    assert ("Found later", "Stays open") in shown["facts"] and save_findings_review.LATER in done["facts"]
    assert _open_classes(vault) == [_LATER] and save_findings.held(vault) == [token]


@pytest.mark.parametrize("closed", ["elsewhere", "expired", "another secret"])
def test_a_link_for_a_finding_that_no_longer_holds_closes_nothing(vault: Path, monkeypatch, closed) -> None:
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    if closed == "expired":
        monkeypatch.setattr(write_intake_settle, "LINK_SECONDS", -1)
    link = _link(_prepare(vault, ref, "dismiss"))
    if closed == "elsewhere":
        save_findings.close(vault, [token])
        _stand(vault, _finding(token, _LATER))
    before = _open_classes(vault)

    for act in (lambda each: write_intake_settle.preview(vault, each, details=False), lambda each: write_intake_settle.confirm(vault, each)):
        with pytest.raises(OpError) as refused:
            act(f"{link}0" if closed == "another secret" else link)
        assert refused.value.code == "CONFIRM_LINK_STALE"
    assert _open_classes(vault) == before and before


def test_a_damaged_record_of_the_checks_closes_nothing_and_says_so(vault: Path, monkeypatch) -> None:
    """Defect: a record that cannot say what stands against a save reads as one against which nothing stands."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    link = _link(_prepare(vault, ref, "dismiss"))
    record = save_check._record_path(vault)
    whole = record.read_bytes()
    record.write_text("{", "utf-8")

    for act in (lambda: _prepare(vault, ref, "dismiss"), lambda: write_intake_settle.preview(vault, link, details=False),
                lambda: write_intake_settle.confirm(vault, link)):
        with pytest.raises(OpError, match="Nothing was closed: the record of the checks cannot be read"):
            act()
    shown = _send(_command("review_memory"), vault, {"mode": "queued-write", "ref": ref})
    assert "cannot be read now" in shown["user_summary"] and shown["stored_text"]["request"]
    other = _send(_command("review_memory"), vault, {"mode": "queued-write", "ref": save_findings.ref_for("0" * 32)})
    assert other["user_summary"].startswith("Not read: the record")
    record.write_bytes(whole)
    assert _open_classes(vault) == [_WRONG] and save_findings.held(vault) == [token]


def _refusals(vault: Path, who, ref: str) -> list[tuple]:
    """What a caller gets for one reference, by reading it and by preparing its closing in each way."""
    said = []
    for act in (lambda: commands.op_review_memory(vault, mode="queued-write", ref=ref),
                lambda: commands.op_triage_memory(vault, item_id=ref, action="dismiss", why="It is right."),
                lambda: commands.op_dismiss_saves(vault, [ref], "It is right.")):
        with request_scope(who), pytest.raises(OpError) as refused:
            act()
        said.append((refused.value.code, refused.value.message, refused.value.remediation, refused.value.details))
    return said


@pytest.mark.parametrize("who", ["restricted login", "read view", "session", "another audience", "a rule of the vault"])
def test_a_caller_with_limited_access_does_not_learn_that_a_save_was_wrong(vault, signed_logins, monkeypatch, who):
    """Defect: a login that may not see a page learns its name, its text, or only that something is wrong with it."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    owner = local_owner_principal(surface="mcp")
    _token, ref = _wrong_save(vault)
    if who == "restricted login":
        caller = _login("login-a")
        restriction = connector_boundary.Snapshot(
            revision="fixture", default_denied_scope_ids=frozenset({"private-scope"}), clients=(), capture_paths=(),
        )
        monkeypatch.setattr(connector_boundary, "snapshot", lambda *_args, **_kwargs: restriction)
    elif who == "read view":
        caller = owner.with_read_view("scene")
    elif who == "session":
        caller = owner.with_authorization_session("an-invented-session")
    elif who == "another audience":
        caller = replace(owner, audience_id="invented-reader")
    else:
        caller = owner
        (vault / "Knowledge Base" / "_access.yaml").write_text("excluded:\n  - Elsewhere\n", encoding="utf-8")
    missing = save_findings.ref_for("0" * 32)

    told = _refusals(vault, caller, ref)

    assert told == _refusals(vault, caller, missing) == _refusals(vault, caller, save_findings.ref_for("not a save"))
    assert "meadow" not in repr(told) and "stands against" not in repr(told)
    assert not save_findings._file(vault, "checks-asked").exists() and _open_classes(vault) == [_WRONG]
    save_check._record_path(vault).write_text("{", "utf-8")  # the refusal says nothing of a record that cannot be read either
    assert _refusals(vault, caller, ref) == told


def test_a_signed_owner_reads_a_wrong_save_and_gets_a_link(vault, signed_logins, monkeypatch):
    """Defect: a chat app signs in as a login of its own, and the transport of such a login calls every other reply missing."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    sender = _login("login-a")
    _token, ref = _wrong_save(vault)
    wire = {"mode": "queued-write", "ref": ref}
    assert write_intake.authoritative_reference_request("review_memory", wire, sender)
    with request_scope(sender), write_intake.receipt_delivery() as delivery:
        shown = commands.op_review_memory(vault, **wire)
    assert shown["stored_text"]["request"] and delivery.reference_found and delivery.needs_release and delivery.stored_details
    with request_scope(sender), write_intake.receipt_delivery() as delivery:
        assert commands.op_triage_memory(vault, item_id=ref, action="dismiss", why="It is right.")["prepared"]["confirm_url"]
    assert delivery.needs_release and delivery.stored_details


def test_a_save_whose_checks_never_ended_is_let_go_with_words_of_its_own(vault: Path, monkeypatch) -> None:
    """Defect: a person is asked whether a page is right, although no page is wrong and only the checks did not end."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    now_ms = save_check._now_ms()
    record = save_check._read(vault) | {
        "found": [_finding(token, save_check.CHECKS_HOLD, check=None, page=None)], "ran_out": ["1" * 32, "2" * 32, token],
        "stuck": {token: {"times": 5, "failed": 0, "since_ms": now_ms, "last_ms": now_ms}}}
    save_check._write(vault, record)

    told = _send(_command("review_memory"), vault, {"mode": "queued-write", "ref": ref})
    assert "Change nothing" in told["next_step"] and "Only when the person wants to end it now" in told["next_step"]
    prepared = _prepare(vault, ref, "dismiss")
    shown = write_intake_settle.preview(vault, _link(prepared), details=True)["finding"]
    done = write_intake_settle.confirm(vault, _link(prepared))

    said = prepared["for_the_person"]
    assert "makes every save in its older way" in said and "lets one save go without a check" in said and "put right" not in said
    assert ("You confirm", "This save goes without a check") in shown["facts"] and "put right" not in repr(shown["facts"])
    assert shown["action"] == "Let this save go without a check" and ("Saves after this", "In the usual way again") in done["facts"]
    record = save_check._read(vault)
    save_check._let_go(vault, record)
    assert record["stuck"] == {} and record["ran_out"] == []


def test_a_save_that_goes_without_its_check_says_nothing_of_the_others_beside_a_later_finding(vault: Path, monkeypatch) -> None:
    """Defect: a page promises the usual way for the saves after this one, and a finding of the same save turned its command off."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    now_ms = save_check._now_ms()
    hold = _finding(token, save_check.CHECKS_HOLD, check=None, page=None)
    save_check._write(vault, save_check._read(vault) | {"found": [hold], "ran_out": ["1" * 32, "2" * 32, token],
                                                       "stuck": {token: {"times": 5, "failed": 0, "since_ms": now_ms, "last_ms": now_ms}}})
    link = _link(_prepare(vault, ref, "dismiss"))
    usual = ("Saves after this", "In the usual way again")
    assert usual in write_intake_settle.preview(vault, link, details=True)["finding"]["facts"]
    _stand(vault, hold, _finding(token, _LATER))

    shown = write_intake_settle.preview(vault, link, details=True)["finding"]["facts"]
    done = write_intake_settle.confirm(vault, link)["facts"]

    assert ("Found later", "Stays open") in shown and save_findings_review.LATER in done and usual not in [*shown, *done]


def test_a_link_that_said_the_text_stays_never_removes_its_last_copy(vault: Path, monkeypatch) -> None:
    """Defect: the save's own journal goes after its time while the page is open, and the same button then deletes the text."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    link = _link(_prepare(vault, ref, "dismiss"))
    (save_audit.journals_of(vault) / f"{token}.jsonl").unlink()
    with pytest.raises(OpError, match="the kept text would now be removed for good"):
        write_intake_settle.confirm(vault, link)
    assert _open_classes(vault) == [_WRONG] and save_findings.held(vault) == [token]
    done = write_intake_settle.confirm(vault, _link(_prepare(vault, ref, "dismiss")))
    assert (save_findings.TEXT, save_findings.LAST.after) in done["facts"] and save_findings.held(vault) == []


def test_a_closing_that_another_process_holds_up_can_be_confirmed_again(vault: Path, monkeypatch) -> None:
    """Defect: a stuck process keeps the page waiting, or the person loses the link although nothing was closed."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    _token, ref = _wrong_save(vault)
    link = _link(_prepare(vault, ref, "dismiss"))
    monkeypatch.setattr(save_findings, "HELD_SECONDS", 0.1)
    with save_findings._closing(vault), pytest.raises(OpError, match="Not changed: another process"):
        write_intake_settle.confirm(vault, link)
    assert write_intake_settle.confirm(vault, link)["user_summary"] == "Closed" and _open_classes(vault) == []


def test_a_kept_text_without_a_finding_is_shown_and_then_removed(vault: Path, monkeypatch) -> None:
    """Defect: a text whose finding was lost with a damaged record can be dropped only on the machine of the service."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    _stand(vault)
    assert "Nothing stands against this save" in _send(
        _command("review_memory"), vault, {"mode": "queued-write", "ref": ref})["user_summary"]
    link = _link(_prepare(vault, ref, "dismiss"))
    _stand(vault, _finding(token, _LATER))
    with pytest.raises(OpError, match="the save changed after this link was made"):
        write_intake_settle.confirm(vault, link)
    _stand(vault)
    assert (save_findings.TEXT, save_findings.STAYS.after) in write_intake_settle.confirm(vault, link)["facts"]
    assert save_findings.held(vault) == []


def test_preparing_refuses_what_the_confirmation_could_not_do(vault: Path, monkeypatch) -> None:
    """Every refusal comes before the link, names what to change, and closes nothing."""
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    _token, ref = _wrong_save(vault)
    kept_ref = _kept_remember(vault, 91)
    for act, says in ((lambda: _prepare(vault, ref, "settle", "landed"), "takes `dismiss` only"),
                      (lambda: _prepare(vault, ref, "dismiss", "landed"), "`outcome` applies to `settle` only"),
                      (lambda: _prepare(vault, ref, "dismiss", why=" "), "say why"),
                      (lambda: _prepare_dismissals(vault, [kept_ref, ref]), "needs a link of its own")):
        with pytest.raises(OpError, match=says):
            act()
    assert _open_classes(vault) == [_WRONG] and not save_findings._file(vault, "checks-asked").exists()
    assert _prepare_dismissals(vault, [ref])["prepared"]["ref"] == ref


def test_a_wrong_save_is_closed_on_the_machine_where_no_page_can_confirm_it(vault: Path, monkeypatch) -> None:
    token, ref = _wrong_save(vault)
    prepared = _prepare(vault, ref, "dismiss")
    assert prepared["prepared"]["command"] == f"evermatter save-core seen {token}" and _open_classes(vault) == [_WRONG]
    monkeypatch.setattr(kept, "person_parts_on", lambda: False)
    with pytest.raises(OpError) as refused:
        _prepare(vault, ref, "dismiss")
    assert refused.value.code == "KEPT_DECISION_UNAVAILABLE"


def test_a_closing_that_the_disk_refuses_says_so_and_keeps_the_finding(vault: Path, monkeypatch) -> None:
    monkeypatch.setenv("EVERMATTER_BASE_URL", _SERVICE)
    token, ref = _wrong_save(vault)
    link = _link(_prepare(vault, ref, "dismiss"))

    def full(*_args, **_more):
        raise OSError(28, "no space")

    with monkeypatch.context() as patched:
        patched.setattr(save_findings.private_state, "write_record", full)
        with pytest.raises(OpError, match="Not changed: the machine of the service could not write"):
            write_intake_settle.confirm(vault, link)
    assert _open_classes(vault) == [_WRONG] and save_findings.held(vault) == [token]
    with monkeypatch.context() as patched:
        patched.setattr(save_findings, "release", full)
        done = write_intake_settle.confirm(vault, link)
    assert save_findings_review.NOT_REMOVED in done["facts"] and _open_classes(vault) == []
    assert save_findings.held(vault) == [token] and _prepare(vault, ref, "dismiss")["prepared"]["confirm_url"]
