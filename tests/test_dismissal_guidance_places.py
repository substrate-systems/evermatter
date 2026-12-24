"""Where a reply holds the guidance on dismissing failed saves, and that a recall beside failed saves still answers."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import test_recall_reply_fits as fits
import test_write_intake
from test_context_catalogue import _built, _page
from test_write_intake_notice import (
    _end_every_grace,
    _failed_in_the_replay,
    _keep_as,
    _login,
    _notice_for,
    _window_started,
    signed_logins,  # noqa: F401 - a fixture
)

from evermatter import (
    auth_sessions,
    command_surface,
    commands,
    disk_report,
    lexstore,
    recall_fit,
    reporting_detail,
    working_set,
    write_intake,
    write_intake_notice,
    write_intake_settle,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.governance import authorization_transport
from evermatter.governance.principal import local_owner_principal, request_scope

drainer = test_write_intake.drainer
managers = test_write_intake.managers
GATHER = write_intake_settle.DISMISSAL_GATHER


def _four_kept_beside_older_failures(vault: Path, who) -> None:
    """Four refused saves inside their naming window and three failures past it, all of `who`."""
    for number in range(4):
        _keep_as(vault, who, f"Kiln glaze notes, batch {number}")
    _end_every_grace(vault)
    for number in range(3):
        old = _failed_in_the_replay(vault, who, {"title": f"Older notes {number}"})
        _window_started(vault, write_intake.ref_for(old), write_intake_notice.naming_window_seconds() + 3600)


def _sent(vault: Path, who, answer) -> dict:
    """The reply of `answer` as the transport sends it to `who`: the save notice, the reporting line, the release."""
    _notice_for(vault, who)  # the counts are read once, so the call under test waits for no first read
    with request_scope(who), write_intake.receipt_delivery() as delivery:
        reply = write_intake_notice.with_save_notice(answer(), _notice_for(vault, who))
        reply = reporting_detail.with_guidance(reply, reporting_detail.CHOICES[reporting_detail.DEFAULT])
        return authorization_transport.release_receipt(
            delivery, who, reply, check_boundary=lambda: None, rewrite=lambda apply: apply(reply))


def _recall(vault: Path):
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    return command_surface.bind_vault(command.leaf, vault, command=command)


def _recall_of(vault: Path, monkeypatch, who, packet: dict[str, Any], **arguments: Any) -> dict:
    """The connector's recall reply for a released `packet`, beside the caller's unsettled saves."""
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    monkeypatch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: write_intake.with_unsettled_writes(
        vault, copy.deepcopy(packet)))
    return _sent(vault, who, lambda: _recall(vault)(turn=fits.TURN, **arguments))


def test_a_recall_beside_kept_and_older_failed_saves_returns_what_the_turn_reached(
    vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """Defect: the notices about failed saves took so much of the default size that the reply was the refusal
    `RECALL_NEEDS_ROOM`, so a person with failed saves got no memory at all."""
    for n in range(12):
        _page(vault, f"kiln-note-{n}", body=f"The kiln glaze log {n}: fired at cone 6. " * 6 + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    sender = _login("login-a")
    _four_kept_beside_older_failures(vault, sender)

    reply = _sent(vault, sender, lambda: _recall(vault)(turn="when was the kiln glaze fired"))

    assert "error" not in reply, reply["error"]
    assert reply["task_context"]["candidates"]
    assert recall_fit.text_chars(reply) <= working_set.DEFAULT_BUDGET_CHARS
    # The fit made room for what the transport then added, so the test covers both notices.
    assert reply["unsettled_writes"]["kept"] == 4 and reply["save_notice"].startswith("7 saves failed; ")


#: Released packets with little and with much beside the leads.
_PACKETS = {
    "every-block": lambda: fits._packet(),  # noqa: SLF001
    "small-memory": lambda: fits._small(),  # noqa: SLF001
    "leads": lambda: fits._packet(  # noqa: SLF001
        agenda=None, turn_slice=None, standing_rules=None, records=None, positions=None),
}


@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
@pytest.mark.parametrize("name", _PACKETS)
def test_no_notice_about_four_kept_saves_turns_a_default_recall_into_a_refusal(
    vault: Path, managers, drainer, signed_logins, monkeypatch, name: str, signed: bool,  # noqa: F811
) -> None:
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    _four_kept_beside_older_failures(vault, who)

    reply = _recall_of(vault, monkeypatch, who, _PACKETS[name]())

    assert "error" not in reply, reply["error"]
    assert reply["task_context"]["candidates"]
    assert recall_fit.text_chars(reply) <= working_set.DEFAULT_BUDGET_CHARS


@pytest.mark.parametrize("size", ({}, {"max_chars": 8000}), ids=("default", "8000"))
def test_the_rows_that_the_turn_reached_stay_beside_the_notices(
    vault: Path, managers, drainer, signed_logins, monkeypatch, size: dict[str, int],  # noqa: F811
) -> None:
    """Defect: the notices took the room of the rows that the turn reached."""
    who = _login("login-a")
    packet = fits._packet(  # noqa: SLF001
        agenda=None, turn_slice=None, standing_rules=None, positions=None, stance=None, task_context=None)
    rows = packet["records"]["entries"][0]["rows"]
    alone = _recall_of(vault, monkeypatch, who, packet, **size)
    _four_kept_beside_older_failures(vault, who)

    beside = _recall_of(vault, monkeypatch, who, packet, **size)

    assert "save_notice" not in alone and beside["save_notice"]
    for reply in (alone, beside):
        assert reply["records"]["entries"][0]["rows"] == rows


def test_a_recall_states_the_redeem_call_once_and_a_save_reply_states_it_for_each_save(
    vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """Defect: the same redeem call stood in every listed save, which took the room of what the turn reached."""
    who = _login("login-a")
    _four_kept_beside_older_failures(vault, who)

    recalled = _recall_of(vault, monkeypatch, who, fits._packet())["unsettled_writes"]  # noqa: SLF001
    saved = _sent(vault, who, lambda: write_intake.with_unsettled_writes(
        vault, {"success": True, "user_summary": "Saved the note."}))["unsettled_writes"]

    assert [save["redeem"] for save in saved["saves"]] == [kept.redeem_call(save["ref"]) for save in saved["saves"]]
    assert recalled["redeem_call"] == kept.redeem_call("<ref>")
    assert recalled["saves"] == [{**save, "redeem": kept.REDEEM_OPERATION} for save in saved["saves"]]
    assert "redeem_call and its ref" in recalled["summary"]
    assert {**recalled, "saves": [], "summary": ""} == {
        **saved, "saves": [], "summary": "", "redeem_call": kept.redeem_call("<ref>")}


def test_a_save_whose_redeem_has_a_row_to_fill_keeps_its_whole_call_in_a_recall() -> None:
    whole = kept.redeem_call("three", "record")
    saves = [{"ref": ref, "state": kept.KEPT, "redeem": kept.redeem_call(ref)} for ref in ("one", "two")]
    block = {"summary": f"Redeem each {write_intake._REDEEM_IN_ENTRY}.",  # noqa: SLF001
             "saves": [*saves, {"ref": "three", "state": kept.KEPT, "redeem": whole}]}

    brief = write_intake.brief_unsettled({"unsettled_writes": block})["unsettled_writes"]

    assert [save["redeem"] for save in brief["saves"]] == [kept.REDEEM_OPERATION, kept.REDEEM_OPERATION, whole]
    assert brief["summary"] == block["summary"]


@pytest.mark.parametrize("signed", (True, False), ids=("signed", "unsigned"))
@pytest.mark.parametrize("summary", ("Memory found 3 leads (studio)", "Saved the note."), ids=("recall", "save"))
def test_the_summary_for_the_person_names_the_unsaved_and_leaves_the_guidance_to_the_block(
    vault: Path, managers, drainer, signed_logins, signed: bool, summary: str,  # noqa: F811
) -> None:
    """Defect: `user_summary`, which an agent repeats to the person, told the person how the agent prepares a
    dismissal, in the same words that the block beside it already held."""
    who = _login("login-a") if signed else local_owner_principal(surface="mcp")
    _four_kept_beside_older_failures(vault, who)

    reply = _sent(vault, who, lambda: write_intake.with_unsettled_writes(
        vault, {"success": True, "user_summary": summary}))

    assert reply["unsettled_writes"]["summary"].count(GATHER) == 1
    said = reply["user_summary"]
    assert said.startswith(summary) and "Not saved earlier: Kiln glaze notes, batch 3" in said
    assert "The input is kept" in said
    assert write_intake_settle.SETTLE_CALL not in said and "dismiss" not in said and "redeem" not in said


def test_a_reply_without_a_readable_block_keeps_the_guidance_in_its_notice(
    vault: Path, managers, drainer, signed_logins, monkeypatch,  # noqa: F811
) -> None:
    """A reply that carries no block, or whose names and block the last login check withholds, still says once how
    the agent prepares a dismissal."""
    sender = _login("login-a")
    _four_kept_beside_older_failures(vault, sender)

    without_block = _sent(vault, sender, lambda: {"success": True, "hits": []})
    monkeypatch.setattr(auth_sessions, "origin_login_state_sync",
                        lambda _who, **_kwargs: auth_sessions.OriginLogin.UNREADABLE)
    withheld = _sent(vault, sender, lambda: write_intake.with_unsettled_writes(
        vault, {"success": True, "user_summary": "Saved the note."}))

    assert "unsettled_writes" not in without_block and "batch 3" in without_block["save_notice"]
    assert withheld["unsettled_writes"]["state"] == "unknown" and "batch 3" not in str(withheld)
    for reply in (without_block, withheld):
        assert reply["save_notice"].count(GATHER) == 1 and str(reply).count(write_intake_settle.SETTLE_CALL) == 1
