"""A kept save is sent again once, with the agent's corrections, and its outcome ends its own row.

Redeem is `manage_memory` operation `review.redeem_save` (OpenSpec keep-every-write-attempt,
task 6.1).
"""

from __future__ import annotations

import json
import os
import pickle
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from functools import wraps
from pathlib import Path
from textwrap import dedent

import pytest
from lifecycle_fixtures import PLANNING_PATH, seed_vault
from record_fixtures import (
    LEDGER_COLLECTION_PATH,
    LEDGER_MANIFEST_TEXT,
    ledger_item,
    setup_ledger_collection,
)
from test_records_bulk_upsert import EVIDENCE, _evidence, _hash
from test_write_intake import (
    _Hold,
    _ledger_declaring_a_status,
    _pages_titled,
    _remember_kwargs,
    _send,
)
from test_write_intake import (
    _short_intake_wait as _short_intake_wait,  # noqa: F401 - the autouse fixture
)
from test_write_intake import drainer as drainer  # noqa: F401 - the fixture, by name
from test_write_intake import managers as managers  # noqa: F401 - the fixture, by name
from test_write_no_loss import _command, _mcp, _mcp_call

from evermatter import (
    collection_refs,
    command_surface,
    records,
    structured_collections,
    write_intake,
    write_intake_access,
    write_intake_redeem,
    write_intake_settle,
    write_intake_sweep,
    write_intake_target,
    writer_lease,
)
from evermatter import write_intake_kept as kept
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import local_owner_principal, request_scope


def _rows(vault: Path) -> list[tuple]:
    """Every intake row: its state, attempts and whether it still holds its arguments."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        return conn.execute(
            "SELECT state, attempt_count, arguments IS NOT NULL FROM intake ORDER BY seq"
        ).fetchall()


def _ledger_entries(vault: Path) -> list[Path]:
    return sorted((vault / LEDGER_COLLECTION_PATH).parent.glob("Entries/*.md"))


def _prepare_record_intake(vault: Path) -> None:
    """Prepare Records and intake before the test checks how a kept save settles."""
    manifest = setup_ledger_collection(vault)
    structured_collections.load_manifest(vault, manifest)
    with write_intake._write(vault, create=True) as conn:  # noqa: SLF001 - prepare the same store as the keeper
        write_intake_access.ensure_index(conn)


def _kept_record(vault: Path, monkeypatch) -> tuple[object, str]:
    """An `add_record` call refused for an unknown option, kept in the form its caller sent."""
    _prepare_record_intake(vault)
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


def _add_ledger_row(mcp, *, slug="quarterly-note") -> dict:
    return _mcp_call(mcp, "add_record", {
        "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(slug=slug), "why": "Log an entry",
    })


def _ledger_edit(record: str, count: int) -> dict:
    return {
        "collection": LEDGER_COLLECTION_PATH, "record": record,
        "changes": {"word_count": count}, "why": "Correct the count",
    }


def _keep_ledger_edit(mcp, record: str) -> str:
    reply = _mcp_call(mcp, "edit_record", {
        **_ledger_edit(record, 60), "options": {"colour": "green"},
    })
    return reply["error"]["kept"]["ref"]


def _ledger_rows(mcp) -> dict:
    reply = _mcp_call(mcp, "query_records", {"collection": LEDGER_COLLECTION_PATH})
    return {row["slug"]: row for row in reply["rows"]}


@pytest.mark.parametrize("override_version", [False, True])
def test_a_redeem_cannot_replace_the_newer_values_of_its_kept_record(
    vault: Path, monkeypatch, override_version: bool,
) -> None:
    """The stale refusal must show current values, and an override cannot move its guard."""
    _prepare_record_intake(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    ref = _keep_ledger_edit(mcp, added["id"])
    newer = _mcp_call(mcp, "edit_record", _ledger_edit(added["id"], 50))
    overrides = {"options": None, **({"record": newer["id"]} if override_version else {})}

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))["error"]

    assert error["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert error["kept"]["ref"] == ref
    assert error["kept"]["current_values"] == {"word_count": 50}
    assert "retry" not in error
    assert _ledger_rows(mcp)["quarterly-note"]["id"] == newer["id"]
    assert _rows(vault) == [("kept", 1, 1)]


@pytest.mark.parametrize("spell_id_as_json", [False, True])
def test_a_redeem_applies_an_edit_to_its_unchanged_record(
    vault: Path, monkeypatch, spell_id_as_json: bool,
) -> None:
    """The JSON form of the same version must bind as that version, and either form can land."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    ref = _keep_ledger_edit(mcp, added["id"])
    overrides = {"options": None}
    if spell_id_as_json:
        row = _ledger_rows(mcp)["quarterly-note"]
        overrides["record"] = json.dumps({
            "record_id": row["record_id"], collection_refs.ITEM_VERSION_COLUMN: row["item_version"],
        })

    saved = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 60
    assert _rows(vault) == [("applied", 1, 0)]


def test_a_record_key_redeem_requires_the_version_seen_when_the_edit_was_kept(
    vault: Path, monkeypatch,
) -> None:
    """A new id cannot authorize an edit kept on an older version."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    ref = _keep_ledger_edit(mcp, _ledger_rows(mcp)["quarterly-note"]["record_id"])
    current = _mcp_call(mcp, "edit_record", _ledger_edit(added["id"], 50))

    overrides = {"record": current["id"], "options": None}
    error = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))["error"]

    assert error["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert error["kept"]["current_values"] == {"word_count": 50}
    assert _ledger_rows(mcp)["quarterly-note"]["id"] == current["id"]
    assert _rows(vault) == [("kept", 1, 1)]


def test_a_record_key_redeem_whose_keep_read_no_version_is_held_to_the_filled_id(
    vault: Path, monkeypatch,
) -> None:
    """Defect: a key-named edit whose keep-time read failed could never be redeemed, whatever id the agent filled in.

    The filled id states the version, and the leaf's guard holds the edit to it inside the commit.
    """
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    record_key = _ledger_rows(mcp)["quarterly-note"]["record_id"]

    def unreadable(*_args, **_kwargs):
        raise OSError("the keep-time read failed")

    with monkeypatch.context() as patch:
        patch.setattr(write_intake_target, "find_row", unreadable)
        ref = _keep_ledger_edit(mcp, record_key)

    saved = _mcp_call(mcp, "manage_memory", _redeem(ref, {"record": added["id"], "options": None}))

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 60
    assert _rows(vault) == [("applied", 1, 0)]


def test_a_kept_record_edit_is_not_redeemed_as_a_retraction(vault: Path, monkeypatch) -> None:
    """Defect: overrides that name the row's other action ran the kept change of one field as a retraction of the
    whole row, and marked the kept save as applied."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    with request_scope(local_owner_principal(surface="mcp")), pytest.raises((ValueError, OpError)):
        writer_lease.invoke_command(
            _command("record_memory"), vault, implicit_idempotency_scope="principal:grouped", action="update",
            collection=LEDGER_COLLECTION_PATH, item_id=added["id"], changes={"word_count": 60},
            why="Correct the count", effective_at="not a date")
    before = _ledger_rows(mcp)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        ((row, form),) = conn.execute("SELECT id, argument_form FROM intake").fetchall()
    assert form == "leaf"

    reply = _mcp_call(mcp, "manage_memory", _redeem(
        write_intake.ref_for(row), {"action": "retract", "changes": None, "effective_at": None}))

    assert "Overrides must keep the original collection edit operation" in reply["error"]["message"], reply
    assert _ledger_rows(mcp) == before
    ((state, _attempts, input_kept),) = _rows(vault)
    assert (state, input_kept) == ("kept", 1)


def _inbox_item(mcp) -> tuple[dict, str]:
    """One plan item with the shipped defaults: its add reply, and its plan id."""
    added = _mcp_call(mcp, "add_plan_item", {
        "collection": PLANNING_PATH, "item": {"title": "Return the ladder"}, "why": "keep it"})
    return added, added["plan_id"]


def _plan_row(mcp) -> dict:
    reply = _mcp_call(mcp, "query_plan_items", {"collection": PLANNING_PATH, "options": {"lifecycle": "all"}})
    return next(row for row in reply["rows"] if "ladder" in row["title"])


@pytest.mark.parametrize("by_key", [False, True], ids=["row-id", "key"])
@pytest.mark.parametrize(("moved", "field", "value"), [
    ({"changes": {"title": "Return both ladders"}}, "title", "Return both ladders"),
    ({"status": "cancelled"}, "status", "cancelled"),
], ids=["changes", "status"])
def test_a_plan_edit_refused_at_the_door_is_redeemed_with_the_corrected_field(
    vault: Path, monkeypatch, moved: dict, field: str, value: str, by_key: bool,
) -> None:
    """Defect: a plan edit has two routes, so the kept call's own operation read as unknown, and its redeem was
    refused for changing the operation though its overrides only repaired the refused field."""
    mcp = _mcp(monkeypatch)
    seed_vault(vault)
    added, plan_id = _inbox_item(mcp)
    refused = _mcp_call(mcp, "edit_plan_item", {
        "collection": PLANNING_PATH, "plan_item": plan_id if by_key else added["id"], "why": "it changed",
        **moved, "colour": "green"})["error"]
    if by_key:
        assert "set `plan_item` to the row's current id" in refused["message"]

    saved = _mcp_call(mcp, "manage_memory", _redeem(
        refused["kept"]["ref"], {"colour": None, "plan_item": added["id"]}))

    assert "error" not in saved, saved["error"]["message"]
    assert saved["redeemed"]["state"] == "applied"
    assert _plan_row(mcp)[field] == value


def test_a_refused_status_move_is_redeemed_with_the_changes_that_it_lacked(vault: Path, monkeypatch) -> None:
    """The refusal names the fields that the status needs, so a redeem that adds them repairs the kept move."""
    mcp = _mcp(monkeypatch)
    seed_vault(vault)
    added, _ = _inbox_item(mcp)
    refused = _mcp_call(mcp, "edit_plan_item", {
        "collection": PLANNING_PATH, "plan_item": added["id"], "why": "it is back", "status": "planned"})["error"]
    assert refused["code"] == "INVALID_PLAN"

    saved = _mcp_call(mcp, "manage_memory", _redeem(refused["kept"]["ref"], {
        "changes": {"commitment": "considering", "horizon": "week"}}))

    assert "error" not in saved, saved["error"]["message"]
    assert saved["redeemed"]["state"] == "applied"
    row = _plan_row(mcp)
    assert (row["status"], row["commitment"], row["horizon"]) == ("planned", "considering", "week")


@pytest.mark.parametrize("by_id", [False, True], ids=["title", "page-id"])
def test_a_refused_page_edit_is_redeemed_with_the_corrected_text(vault: Path, monkeypatch, by_id: bool) -> None:
    """Defect: an edit of a page has several routes, so its redeem was refused for changing the operation."""
    mcp = _mcp(monkeypatch)
    created = _mcp_call(mcp, "create_note", {
        "title": "Ladder", "content": "# Ladder\n\n## Observations\n\n- [finding] It leans on the shed. #shed\n",
        "unlinked_reason": "a page of its own"})
    assert "error" not in created, created
    refused = _mcp_call(mcp, "edit_note", {
        "note": created["id"] if by_id else "Ladder", "action": "replace_text", "old_text": "No such line.",
        "new_text": "Tamlin borrowed it.", "why": "it was lent", "unlinked_reason": "a page of its own"})["error"]

    saved = _mcp_call(mcp, "manage_memory", _redeem(refused["kept"]["ref"], {"old_text": "It leans on the shed."}))

    assert "error" not in saved, saved["error"]["message"]
    assert saved["redeemed"]["state"] == "applied"
    assert "Tamlin borrowed it." in _mcp_call(mcp, "read_page", {"page": "Ladder"})["body"]


def test_a_record_redeem_while_its_collection_is_busy_says_to_send_it_again(vault: Path, monkeypatch) -> None:
    """Defect: a store that was busy for a moment made the redeem answer that its target could not be verified."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    ref = _keep_ledger_edit(mcp, _ledger_rows(mcp)["quarterly-note"]["record_id"])
    redeem = _redeem(ref, {"record": added["id"], "options": None})

    def taken(*_args, **_kwargs):
        raise connection.busy("another save is still running; retry shortly")

    with monkeypatch.context() as busy:
        busy.setattr(write_intake_target, "_row_key", taken)
        refused = _mcp_call(mcp, "manage_memory", redeem)["error"]

    assert refused["code"] == "COLLECTION_STORE_BUSY" and refused["kept"]["ref"] == ref
    assert [(state, held) for state, _attempts, held in _rows(vault)] == [("kept", 1)]
    landed = _mcp_call(mcp, "manage_memory", redeem)
    assert "error" not in landed, landed
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 60


def test_a_record_key_edit_whose_keep_read_no_version_is_not_redeemed_over_a_later_save(
    vault: Path, monkeypatch,
) -> None:
    """Defect: the row's current id let a kept edit with no recorded version overwrite the later save.

    The later save set another value, so the kept edit stays listed. That save is known to have written the row,
    and no recorded version shows which values came after the keep.
    """
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    record_key = _ledger_rows(mcp)["quarterly-note"]["record_id"]

    def unreadable(*_args, **_kwargs):
        raise OSError("the keep-time read failed")

    with monkeypatch.context() as patch:
        patch.setattr(write_intake_target, "find_row", unreadable)
        ref = _keep_ledger_edit(mcp, record_key)
    newer = _mcp_call(mcp, "edit_record", _ledger_edit(added["id"], 50))
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert conn.execute("SELECT superseded_at IS NOT NULL FROM intake").fetchall() == [(0,)]

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"record": newer["id"], "options": None}))["error"]

    assert error["code"] == "KEPT_SAVE_TARGET_UNVERIFIED"
    assert error["kept"]["current_values"] == {"word_count": 50}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 50
    assert _rows(vault) == [("kept", 1, 1)]


def test_a_refused_record_key_edit_keeps_the_supplied_version_in_its_retry(vault, monkeypatch):
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    ref = _keep_ledger_edit(mcp, _ledger_rows(mcp)["quarterly-note"]["record_id"])
    overrides = {"record": added["id"], "options": {"shade": "blue"}}

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))["error"]

    assert error["kept"]["redeem"]["arguments"] == _redeem(ref, overrides)
    assert "set `record`" not in error["message"]


def test_a_record_key_redeem_only_applies_after_the_caller_supplies_the_recorded_id(
    vault: Path, monkeypatch,
) -> None:
    """The redeem must not upgrade a key to a version on the caller's behalf."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    added = _add_ledger_row(mcp)
    record_key = _ledger_rows(mcp)["quarterly-note"]["record_id"]
    ref = _keep_ledger_edit(mcp, record_key)

    refused = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))
    assert refused["error"]["kept"]["ref"] == ref
    assert _ledger_rows(mcp)["quarterly-note"]["id"] == added["id"]

    saved = _mcp_call(mcp, "manage_memory", _redeem(ref, {"record": added["id"], "options": None}))

    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 60
    assert _rows(vault) == [("applied", 2, 0)]


def test_a_redeem_on_another_record_runs_a_new_edit_and_leaves_the_original_kept(
    vault: Path, monkeypatch,
) -> None:
    """A different-target edit owns the kept row until it finishes and leaves it redeemable."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    first = _add_ledger_row(mcp)
    second = _add_ledger_row(mcp, slug="another-note")
    ref = _keep_ledger_edit(mcp, first["id"])

    send = writer_lease.invoke_command
    entered, release = threading.Event(), threading.Event()

    def pause_dispatch(command, *args, **kwargs):
        if command.name == "record_memory" and kwargs.get("item_id") == second["id"]:
            entered.set()
            assert release.wait(30)
        return send(command, *args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", pause_dispatch)
    switched = _redeem(ref, {"record": second["id"], "options": None})
    original = _redeem(ref, {"options": None})
    saved = {}
    pending = threading.Thread(
        target=lambda: saved.update(_mcp_call(mcp, "manage_memory", switched)), daemon=True,
    )
    pending.start()
    try:
        assert entered.wait(30)
        busy = _mcp_call(mcp, "manage_memory", original)
        assert busy["error"]["code"] == "MUTATION_BUSY"
    finally:
        release.set()
        pending.join(30)

    assert saved["redeemed"] == {"ref": ref, "state": "kept"}
    rows = _ledger_rows(mcp)
    assert rows["quarterly-note"]["id"] == first["id"]
    assert rows["another-note"]["word_count"] == 60
    assert _rows(vault) == [("kept", 1, 1)]
    replay = _mcp_call(mcp, "manage_memory", switched)
    assert replay["redeemed"] == saved["redeemed"]
    assert _ledger_rows(mcp)["another-note"]["id"] == rows["another-note"]["id"]
    assert _mcp_call(mcp, "manage_memory", original)["redeemed"] == {"ref": ref, "state": "applied"}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 60


def test_a_redeem_of_an_edit_kept_with_no_row_runs_as_a_new_edit_in_another_collection(
    vault: Path, monkeypatch,
) -> None:
    """Defect: an edit kept with no row recorded only its collection, and a redeem naming a row of another
    collection wrote there as the kept save, closing the kept row with nothing written where it was meant."""
    setup_ledger_collection(vault)
    other = "Knowledge Base/Records/Archive/_collection.md"
    (vault / other).parent.joinpath("Entries").mkdir(parents=True)
    (vault / other).write_text(LEDGER_MANIFEST_TEXT.replace(
        "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31", "0c3b9a51-7d4e-4f2a-8e61-2b5d9c7f1a04"), encoding="utf-8")
    mcp = _mcp(monkeypatch)
    _add_ledger_row(mcp)
    elsewhere = _mcp_call(mcp, "add_record", {"collection": other, "item": ledger_item(), "why": "Log an entry"})
    ref = _mcp_call(mcp, "edit_record", {
        "collection": LEDGER_COLLECTION_PATH, "changes": {"word_count": 60}, "why": "Correct the count",
        "options": {"colour": "green"},
    })["error"]["kept"]["ref"]

    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {"collection": other, "record": elsewhere["id"], "options": None}))

    assert reply["redeemed"] == {"ref": ref, "state": "kept"}
    assert _ledger_rows(mcp)["quarterly-note"]["word_count"] == 42
    assert [(state, kept_arguments) for state, _attempts, kept_arguments in _rows(vault)] == [("kept", 1)]


@pytest.mark.parametrize("still_unreadable", [False, True], ids=["read-at-redeem", "unreadable-at-redeem"])
def test_a_redeem_cannot_choose_another_record_when_the_kept_target_was_unreadable(
    vault: Path, monkeypatch, still_unreadable: bool,
) -> None:
    """An unknown old target must not let a redeem that names another record close the kept row.

    The kept call names its record by key alone, and its keep reads nothing, so no version refuses the
    other record's id. The redeem reads the kept call's key again: a readable one makes the call a new edit of the
    other record, and the kept row stays. One still unreadable cannot tell the rows apart, so nothing runs.
    """
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    first = _add_ledger_row(mcp)
    second = _add_ledger_row(mcp, slug="another-note")
    real_key = write_intake_target.key
    with monkeypatch.context() as patch:
        # No share of the keep's bound is left for reads, so the keep records no target and no version.
        patch.setattr(kept, "_KEY_SHARE", 0.0)
        ref = _keep_ledger_edit(mcp, _ledger_rows(mcp)["quarterly-note"]["record_id"])

    overrides = {"record": second["id"], "options": None}
    with monkeypatch.context() as patch:
        if still_unreadable:
            # Only the merged call names the other record's id; every other key read fails.
            patch.setattr(write_intake_target, "key", lambda root, custody, leaf, *args, **kwargs: (
                real_key(root, custody, leaf, *args, **kwargs) if leaf.get("item_id") == second["id"] else None))
        reply = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))

    rows = _ledger_rows(mcp)
    assert rows["quarterly-note"]["id"] == first["id"]
    if still_unreadable:
        assert reply["error"]["code"] == "KEPT_SAVE_TARGET_UNVERIFIED"
        assert rows["another-note"]["id"] == second["id"]
    else:
        assert rows["another-note"]["word_count"] == 60
    assert [(state, kept_arguments) for state, _attempts, kept_arguments in _rows(vault)] == [("kept", 1)]


def test_a_changed_record_redeem_omits_a_value_blocked_by_egress(vault: Path, monkeypatch) -> None:
    """Current values in the kept attachment must go through the error egress filter."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    original = _add_ledger_row(mcp)
    sent = _ledger_edit(original["id"], 60)
    sent["changes"]["exact_text"] = "Corrected description"
    refused = _mcp_call(mcp, "edit_record", {**sent, "options": {"colour": "green"}})
    ref = refused["error"]["kept"]["ref"]
    secret = "Authorization: Bearer " + "T3st" * 8
    newer = _ledger_edit(original["id"], 50)
    newer["changes"]["exact_text"] = secret
    assert _mcp_call(mcp, "edit_record", newer)["outcome"] == "committed"

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))["error"]

    assert error["code"] == "KEPT_SAVE_TARGET_CHANGED"
    assert error["kept"]["current_values"] == {"word_count": 50}
    assert error["kept"]["withheld_fields"] == ["exact_text"]
    assert secret not in json.dumps(error)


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


def test_a_redeem_retries_a_failed_receipt_update_without_dispatching_the_save_again(
    vault: Path, monkeypatch,
) -> None:
    mcp, ref = _kept_record(vault, monkeypatch)
    at_receipt, release = threading.Event(), threading.Event()
    end = write_intake_redeem._end
    store = write_intake._write
    invoke = writer_lease.invoke_command
    sends = []

    @contextmanager
    def reject_final_update(*args, **kwargs):
        with store(*args, **kwargs) as conn:
            conn.set_authorizer(
                lambda action, table, column, *_: sqlite3.SQLITE_DENY
                if (action, table, column) == (sqlite3.SQLITE_UPDATE, "intake", "finished_at")
                else sqlite3.SQLITE_OK
            )
            yield conn

    def fail_once(root, intake_id, claim, ending, **kwargs):
        if ending[0] == write_intake.APPLIED and not at_receipt.is_set():
            assert ending[3]["id"]
            at_receipt.set()
            assert release.wait(10)
            with monkeypatch.context() as fault:
                fault.setattr(write_intake, "_write", reject_final_update)
                return end(root, intake_id, claim, ending, **kwargs)
        return end(root, intake_id, claim, ending, **kwargs)

    @wraps(invoke)
    def record_send(command, *args, **kwargs):
        if command.name == "record_memory":
            sends.append(command.name)
        return invoke(command, *args, **kwargs)

    def redeem():
        return _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))

    monkeypatch.setattr(write_intake_redeem, "_end", fail_once)
    monkeypatch.setattr(writer_lease, "invoke_command", record_send)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(redeem)
        try:
            assert at_receipt.wait(10)
            assert len(_ledger_entries(vault)) == 1
            assert redeem()["error"]["code"] == "MUTATION_BUSY"
        finally:
            release.set()
        assert first.result(timeout=10)["error"]["code"] == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"

    assert _rows(vault) == [("redeeming", 1, 1)]
    recovered = redeem()

    assert recovered["redeemed"] == {"ref": ref, "state": "applied"}
    assert "id" not in recovered and "path" not in recovered
    assert redeem() == recovered
    assert _rows(vault) == [("applied", 1, 0)]
    assert sends == ["record_memory"] and len(_ledger_entries(vault)) == 1


def test_a_redeemed_save_gives_its_place_under_the_kept_row_cap_to_the_next_refusal(
    vault: Path, monkeypatch
) -> None:
    """Defect: an applied row held its place in the row cap until it aged out, so once a login had
    redeemed as many saves as the cap allows, no refused save of its was kept for a week."""
    monkeypatch.setenv("EVERMATTER_KEPT_WRITE_MAX_ROWS", "1")
    mcp, ref = _kept_record(vault, monkeypatch)
    assert _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))["redeemed"] == {
        "ref": ref, "state": "applied"}

    refused = _mcp_call(mcp, "add_record", {
        "collection": LEDGER_COLLECTION_PATH, "item": ledger_item(), "why": "a second entry",
        "options": {"colour": "blue"},
    })["error"]

    assert refused["kept"]["ref"] != ref
    assert sorted(_rows(vault)) == [("applied", 1, 0), ("kept", 1, 1)]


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


def test_a_retry_never_offers_a_credential_or_its_redaction_as_an_override(vault: Path, monkeypatch) -> None:
    from test_governance_postfilter import AWS_KEY

    mcp, ref = _kept_record(vault, monkeypatch)
    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": AWS_KEY}))["error"]

    assert AWS_KEY not in str(error)
    assert error["kept"]["ref"] == ref
    assert error["kept"]["overrides_not_kept"]
    assert "redeem" not in error["kept"]


def test_a_refused_redeem_offers_itself_again_with_the_overrides_it_sent(vault: Path, monkeypatch) -> None:
    """Defect: a refused redeem offered a redeem of its ref alone, as the row keeps only the original input, so an
    agent that sent that redeem lost every override it had sent, such as a project added to the save."""
    mcp, ref = _kept_record(vault, monkeypatch)
    overrides = {"options": {"shade": "blue"}, "why": "record the corrected entry"}

    error = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))["error"]

    assert error["kept"]["redeem"]["arguments"] == _redeem(ref, overrides)


@pytest.mark.parametrize("retry_receipt", [False, True])
def test_a_kept_save_whose_redeem_was_refused_with_overrides_says_wherever_it_is_listed_that_they_are_not_kept(
    vault: Path, monkeypatch, retry_receipt: bool,
) -> None:
    """Defect: after a redeem with overrides was refused, the kept save's receipt and the later replies that list it
    offered a redeem of its ref alone and said nothing of those overrides, so an agent sent it without its corrections.
    A refused redeem that sent no overrides leaves nothing to say."""
    mcp, ref = _kept_record(vault, monkeypatch)
    owner = local_owner_principal(surface="mcp")

    def offered() -> list[dict]:
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            conn.execute("UPDATE intake SET told_at = ?", (0,))
        with request_scope(owner):
            receipt = write_intake.read(vault, ref=ref)["queued_write"]
            listed = write_intake.with_unsettled_writes(vault, {"user_summary": "Recalled."})["unsettled_writes"]
        return [receipt, *listed["saves"]]

    correction = _redeem(ref, {"options": {"shade": "blue"}, "why": "record the corrected entry"})
    if retry_receipt:
        # A failed save can still retain its arguments. Its next refusal must report the new state.
        with sqlite3.connect(write_intake.store_path(vault)) as conn:
            conn.execute("UPDATE intake SET state = ? WHERE state = ?", (write_intake.FAILED, kept.KEPT))

        def unavailable(*_args, **_kwargs):
            raise sqlite3.OperationalError("receipt unavailable")

        with monkeypatch.context() as blocked:
            blocked.setattr(write_intake_redeem, "_end", unavailable)
            _mcp_call(mcp, "manage_memory", correction)
    reply = _mcp_call(mcp, "manage_memory", correction)
    with_overrides = offered()
    if retry_receipt:
        assert reply["redeemed"]["state"] == with_overrides[0]["state"] == kept.KEPT
    _mcp_call(mcp, "manage_memory", _redeem(ref, {}))
    without = offered()

    assert [(save["redeem"]["arguments"]["arguments"], save.get("overrides_not_kept")) for save in with_overrides] == [
        ({"ref": ref}, True), ({"ref": ref}, True)]
    assert [save.get("overrides_not_kept") for save in without] == [None, None]


def test_a_redeem_refused_with_overrides_records_only_the_declared_fields(
    vault: Path, monkeypatch,
) -> None:
    """Keep the known fields without any arbitrary override key, value, or validator's rendering of either."""
    mcp, ref = _kept_record(vault, monkeypatch)
    link = "https://files.example.test/upload/abc123?sig=s3cr3t"
    _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": {"shade": link}, "why": "record the corrected entry"}))

    with request_scope(local_owner_principal(surface="mcp")):
        saved = write_intake.read(vault, ref=ref)["queued_write"]

    stored = saved["error"]
    assert "options, why" in stored["message"]
    assert stored["overrides_fields"] == ["options", "why"]
    assert all(value not in str(stored) for value in ("shade", "s3cr3t", "corrected entry"))
    assert saved["overrides_not_kept"]


def test_a_redeem_refused_for_an_override_that_is_no_field_names_that_key(vault: Path, monkeypatch) -> None:
    """Defect: a redeem whose override keys were none of the tool's fields stored "The save was refused. Correct the
    input" and named nothing, so the next agent resent the same wrong key."""
    mcp, ref = _kept_record(vault, monkeypatch)
    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {"colour_choice": "green", "a key with words": "x"}))
    assert reply["error"]["code"] == "INVALID_ARGUMENT"

    with request_scope(local_owner_principal(surface="mcp")):
        stored = write_intake.read(vault, ref=ref)["queued_write"]["error"]

    assert "`colour_choice`" in stored["message"] and "not a field of add_record" in stored["message"]
    assert "1 other key" in stored["message"] and "words" not in str(stored) and "green" not in str(stored)
    assert stored["overrides_unknown"] == ["colour_choice"] and stored["remediation"]


def test_a_refused_redeem_does_not_store_a_validator_escaped_override(vault, monkeypatch):
    """Observation validation renders invalid tags with repr, which can retain an escaped override."""
    from test_observe_memory import PAGE, _page_source, _write_page

    _write_page(vault, source=_page_source("# Observe\n\n## Observations\n\n- [rule] Opens. ^opening\n"))
    mcp = _mcp(monkeypatch)
    sent = {"note": PAGE, "category": "rule", "text": "Opens at ten.", "tags": ["invalid original"]}
    original = _mcp_call(mcp, "add_observation", sent)["error"]
    assert original["code"] == "INVALID_SEMANTIC_TAG"
    ref = original["kept"]["ref"]
    tag = "private\tvalue"
    reply = _mcp_call(mcp, "manage_memory", _redeem(ref, {"tags": [tag]}))["error"]
    assert reply["code"] == "INVALID_SEMANTIC_TAG"

    with request_scope(local_owner_principal(surface="mcp")):
        saved = write_intake.read(vault, ref=ref)["queued_write"]

    stored = saved["error"]
    assert stored["code"] == "INVALID_SEMANTIC_TAG"
    assert saved["overrides_not_kept"] and stored["overrides_fields"] == ["tags"]
    assert "tags" in stored["message"] and "private" not in str(stored)


def test_a_kept_create_entity_can_be_redeemed_with_its_missing_arguments(vault, monkeypatch):
    """A kept grouped command can contain default nulls for other operations."""
    mcp = _mcp(monkeypatch)
    name = "Fixture Paper Guild"
    reply = _mcp_call(mcp, "manage_memory", {
        "operation": "connections.create_entity", "arguments": {"name": name},
    })
    refused = reply["result"]["error"]
    assert refused["code"] == "MISSING_ARGUMENT"
    ref = refused["kept"]["ref"]

    correction = {
        "entity_type": "organization",
        "summary": "A paper guild that holds regular training sessions.",
    }
    refused = _mcp_call(mcp, "manage_memory", _redeem(ref, {**correction, "limit": 8}))["error"]
    assert refused["code"] == "INVALID_OPERATION_ARGUMENTS" and "limit" in refused["message"]
    applied = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))

    assert applied.get("redeemed") == {"ref": ref, "state": "applied"}, applied
    found = _mcp_call(mcp, "inspect_memory", {
        "operation": "connections.resolve_entity", "arguments": {"name": name},
    })["result"]
    assert len(found["candidates"]) == 1
    [(state, _attempts, input_kept)] = _rows(vault)
    assert (state, input_kept) == ("applied", 0)


def test_an_applied_save_keeps_nothing_of_the_overrides_that_a_refused_redeem_sent(vault: Path, monkeypatch) -> None:
    """Defect: the row kept a refused redeem's overrides after a later redeem applied the save, although an applied
    save drops its input."""
    mcp, ref = _kept_record(vault, monkeypatch)
    _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": {"shade": "blue"}, "why": "record the corrected entry"}))

    applied = _mcp_call(mcp, "manage_memory", _redeem(ref, {"options": None}))

    assert applied["redeemed"]["state"] == "applied"
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        stored = conn.execute("SELECT * FROM intake").fetchall()
    assert [value for row in stored for value in row if "corrected entry" in str(value)] == []


def test_a_busy_redeem_is_refused_kept_and_never_queued_then_lands_once(
    vault: Path, managers, drainer, monkeypatch
) -> None:
    """Defect: a busy redeem queued its merged call, a second copy that could write later."""
    _writer, holder = managers
    # The merged call never queues, so it waits as an unqueued save does: shorten that wait.
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "0.3")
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


def test_a_busy_redeem_that_still_names_two_kinds_is_refused_at_once(vault: Path, managers, drainer, monkeypatch) -> None:
    """Defect: the redeem skipped the early check, so its caller waited out the busy boundary for a busy answer."""
    from evermatter import schema as schema_module

    _writer, holder = managers
    # Set the wait long so a redeem that waits shows as a busy answer, not a refusal.
    monkeypatch.setenv("EVERMATTER_CAPTURE_WAIT_SECONDS", "5")
    capture, schema = _command("capture_source"), schema_module.load_source_schema(vault)
    two = {"title": "Pasted terms", "content": "The terms.", "source_kind": "article", "source_type": "book"}
    with pytest.raises(ValueError, match="source_kind") as refused:
        _send(capture, vault, two, injected=(schema,))
    ref = refused.value.kept["ref"]

    with _Hold(holder, vault), pytest.raises(ValueError, match="source_kind") as again:
        _send(_command("triage_memory"), vault,
              {"ref": ref, "action": "redeem-save", "overrides": {"title": "Pasted terms, again"}})

    assert getattr(again.value, "code", None) != "MUTATION_BUSY"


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


_REDEEM_THEN_DIE = dedent(
    """
    import json
    import os
    import sys
    from pathlib import Path

    from evermatter import client_artifacts, commands, evidence_reuse, graph_sync, write_intake_redeem, writer_lease
    from evermatter.governance.principal import local_owner_principal, request_scope

    root, cut, ref, overrides = Path(sys.argv[1]), sys.argv[2], sys.argv[3], json.loads(sys.argv[4])
    # As `_intake_bounds_off_the_runner_clock` does for the test process: a slow runner must not refuse this redeem.
    writer_lease._FOREGROUND_CLAIM_READ_SECONDS = 5.0

    def die(*_args, **_kwargs):
        os._exit(70)

    if cut == "partial_receipt_written":
        reuse = evidence_reuse.reuse
        def refuse_second_file(*args, **kwargs):
            if kwargs["filename"] == "card-1.png":
                raise client_artifacts.SafeFetchError("INVALID_FILE", "the second file was refused")
            return reuse(*args, **kwargs)
        evidence_reuse.reuse = refuse_second_file

    if cut == "before_claim":
        write_intake_redeem._merged_call = die
    elif cut == "terminal_persisted":
        writer_lease.IdempotencyStore._after_terminal_persisted = die
    elif cut in ("commit_receipt_written", "partial_receipt_written"):
        write_receipt = graph_sync.write_graph_commit_receipt
        def die_after_the_receipt(vault_root, receipt):
            if cut == "partial_receipt_written":
                assert receipt.canonical_disposition == "committed_failure"
            write_receipt(vault_root, receipt)
            die()
        graph_sync.write_graph_commit_receipt = die_after_the_receipt
    else:
        log_phase = writer_lease.log_active_mutation_phase
        def die_at_the_phase(phase, **fields):
            log_phase(phase, **fields)
            if phase == cut:
                die()
        writer_lease.log_active_mutation_phase = die_at_the_phase
    triage = next(command for command in commands.product_commands_for("mcp")
                  if command.name == "triage_memory")
    with request_scope(local_owner_principal(surface="mcp")):
        writer_lease.invoke_command(triage, root, ref=ref, action="redeem-save",
                                    overrides=overrides)
    """
)


def _kept_remember(vault: Path, number: int) -> str:
    """A `remember` refused for an unknown note type, kept; the redeem that fixes it drops it."""
    with pytest.raises((OpError, ValueError)) as refused:
        _send(_command("remember"), vault,
              {**_remember_kwargs(vault, number), "note_type": "no-such-type"})
    return refused.value.kept["ref"]


def test_an_unconfirmed_kept_save_does_not_advise_a_redeem_that_will_be_refused(vault: Path, monkeypatch) -> None:
    mcp = _mcp(monkeypatch)
    ref = _kept_remember(vault, 90)
    request = _redeem(ref, {"note_type": None})
    invoke = writer_lease.invoke_command

    def interrupted(command, *args, **kwargs):
        if command.name == "remember":
            raise OpError(
                "MUTATION_ACKNOWLEDGEMENT_PENDING", "The save has not answered.",
                details={"status": "uncertain", "committed": None, "retry_after_ms": 500},
            )
        return invoke(command, *args, **kwargs)

    with monkeypatch.context() as paused:
        paused.setattr(writer_lease, "invoke_command", interrupted)
        first = _mcp_call(mcp, "manage_memory", request)["error"]
    repeated = _mcp_call(mcp, "manage_memory", request)["error"]
    assert first["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING", first
    assert repeated["code"] == "KEPT_SAVE_NEEDS_OWNER", repeated
    assert "retry" not in first and "retry" not in repeated, (first, repeated)
    assert "decide_review_item" in first["message"] and "same call again" not in first["message"], first
    # A save whose target cannot have changed ends on the redeem that the settled row accepts, not on a resend.
    step = write_intake_settle.unknown_step("Note", read_first=False, redeemed=True)
    assert "redeem the kept save" in step and "same call again" not in step


def test_an_unconfirmed_redeem_where_confirmation_is_off_asks_for_no_settlement_that_fails(monkeypatch) -> None:
    """Defect: on a memory that cannot take the person's confirmation, the step of a kept save that a redeem left
    unknown told the agent to prepare a not-landed settlement, which that memory refuses."""
    monkeypatch.setattr(kept, "person_parts_on", lambda: False)
    # A row kept for a refusal reads as read-first, so only a row classified not read-first reaches this step.
    step = write_intake_settle.unknown_step("Note", read_first=False, redeemed=True)

    assert "not confirmed yet" in step and "stays listed" in step, step
    assert "prepare its settlement" not in step and "redeem the kept save" not in step, step


def test_a_redeem_that_committed_part_of_its_save_keeps_its_own_next_step(vault: Path, monkeypatch) -> None:
    """A committed partial result is not an unknown outcome: the redeem must not tell the agent to resend it whole."""
    mcp = _mcp(monkeypatch)
    ref = _kept_remember(vault, 88)
    invoke = writer_lease.invoke_command

    def partly_applied(command, *args, **kwargs):
        if command.name == "remember":
            raise writer_lease._PartialResultLost(None)  # noqa: SLF001
        return invoke(command, *args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", partly_applied)
    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": None}))["error"]
    assert "send only what it lacks" in error["message"], error
    assert "Whether it was saved is not known" not in error["message"], error
    assert "redeem the kept save" not in error["message"], error


def test_a_redeem_whose_head_report_is_owed_does_not_advise_the_refused_retry(vault: Path, monkeypatch) -> None:
    """A head report still owed asks for a same-identity retry, which a second redeem refuses."""
    mcp = _mcp(monkeypatch)
    ref = _kept_remember(vault, 87)
    invoke = writer_lease.invoke_command
    owed = writer_lease.head_unreported(
        message="The save committed, and its head is not recorded yet.",
        remediation="Send the same call again shortly with the same request identity.",
        fate="Its save is held until the head is recorded.",
        binding={"store_id": "s", "commit_seq": 1, "head_hash": "0" * 64},
    )

    def unreported(command, *args, **kwargs):
        if command.name == "remember":
            raise owed
        return invoke(command, *args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", unreported)
    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": None}))["error"]
    assert "same request identity" not in error["message"], error
    assert "decide_review_item" in error["message"], error


def test_a_refused_note_type_is_not_kept_in_the_validation_message(vault: Path, monkeypatch) -> None:
    mcp = _mcp(monkeypatch)
    ref = _kept_remember(vault, 89)
    correction = "rejected-override-type"
    error = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": correction}))["error"]
    assert correction in error["message"]
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert correction not in str(conn.execute("SELECT * FROM intake").fetchall())
    applied = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": None}))
    assert applied["redeemed"]["state"] == "applied"
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        assert correction not in str(conn.execute("SELECT * FROM intake").fetchall())


def test_a_preview_override_leaves_the_original_save_available_to_redeem(vault: Path, monkeypatch) -> None:
    """A preview of a corrected save must not close the row or erase its only input."""
    mcp = _mcp(monkeypatch)
    ref = _kept_remember(vault, 88)
    before = write_intake.read(vault, ref)["queued_write"]["arguments"]
    correction = {"note_type": None}

    preview = _mcp_call(mcp, "manage_memory", _redeem(ref, {**correction, "validate_only": True}))

    assert preview.get("error", {}).get("code") == "INVALID_ARGUMENT", preview.get("redeemed")
    assert preview["error"]["kept"]["ref"] == ref
    kept = write_intake.read(vault, ref)["queued_write"]
    assert kept["state"] == "kept" and kept["arguments"] == before
    assert not _pages_titled(vault, before["title"])

    saved = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))
    assert saved["redeemed"] == {"ref": ref, "state": "applied"}
    assert len(_pages_titled(vault, before["title"])) == 1


@pytest.mark.parametrize("crash", [False, True], ids=["live", "cached"])
def test_an_experiment_redeem_that_needs_a_vocabulary_decision_keeps_the_input(
    vault: Path, monkeypatch, crash: bool,
) -> None:
    mcp = _mcp(monkeypatch)
    title = "Prepared neighbouring trial"
    sent = {"title": title, "content": "# Trial\n\n## Hypothesis\n\nA bounded trial.\n",
            "note_type": "no-such-type"}
    with pytest.raises((OpError, ValueError)) as refused:
        _send(_command("remember"), vault, sent)
    ref = refused.value.kept["ref"]
    before = write_intake.read(vault, ref)["queued_write"]["arguments"]
    correction = {"note_type": "experiment", "domain": "wealth", "started": "2026-05-18",
                  "duration": "one day", "status": "draft"}

    if crash:
        _redeem_and_die(vault, "terminal_persisted", ref, correction)
        assert write_intake_sweep.sweep(vault) == 1
    else:
        prepared = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))
        assert prepared["mutated"] is False
        assert prepared["vocabulary_decision"] == "required"
        assert prepared["redeemed"] == {"ref": ref, "state": "kept"}

    kept = write_intake.read(vault, ref)["queued_write"]
    assert kept["state"] == "kept" and kept["arguments"] == before
    assert not _pages_titled(vault, title)


def test_a_redeem_retries_a_failed_release_after_a_vocabulary_preparation(
    vault: Path, monkeypatch,
) -> None:
    mcp = _mcp(monkeypatch)
    title = "Prepared neighbouring trial"
    with pytest.raises((OpError, ValueError)) as refused:
        _send(_command("remember"), vault,
              {"title": title, "content": "# Trial\n\n## Hypothesis\n\nA bounded trial.\n",
               "note_type": "no-such-type"})
    ref = refused.value.kept["ref"]
    before = write_intake.read(vault, ref)["queued_write"]
    correction = {"note_type": "experiment", "domain": "wealth", "started": "2026-05-18",
                  "duration": "one day", "status": "draft"}
    invoke = writer_lease.invoke_command
    prepared = []

    @wraps(invoke)
    def observe_preparation(command, *args, **kwargs):
        result = invoke(command, *args, **kwargs)
        if command.name == "remember":
            prepared.append((result["mutated"], result["vocabulary_decision"]))
        return result

    release = write_intake_redeem._release

    def busy_at_release(*args, **kwargs):
        with closing(sqlite3.connect(write_intake.store_path(vault))) as blocker, blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with monkeypatch.context() as fault:
                fault.setattr(write_intake, "_STORE_TIMEOUT_SECONDS", 0)
                return release(*args, **kwargs)

    monkeypatch.setattr(writer_lease, "invoke_command", observe_preparation)
    with monkeypatch.context() as fault:
        fault.setattr(write_intake_redeem, "_release", busy_at_release)
        interrupted = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))["error"]

    assert interrupted["code"] == "MUTATION_BUSY"
    assert _rows(vault) == [("redeeming", 1, 1)]
    another = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": None}))
    assert another["error"]["code"] == "MUTATION_BUSY"

    recovered = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))

    assert recovered["redeemed"] == {"ref": ref, "state": before["state"]}
    assert recovered["mutated"] is False
    assert write_intake.read(vault, ref)["queued_write"]["arguments"] == before["arguments"]
    assert prepared == [(False, "required")]
    assert not _pages_titled(vault, title)


@contextmanager
def _release_fails_once(vault: Path, monkeypatch):
    """The first return of a redeem's row to its kept state meets a busy store; later ones go through."""
    release = write_intake_redeem._release
    failed = []

    def busy_at_release(*args, **kwargs):
        if failed:
            return release(*args, **kwargs)
        failed.append(True)
        with closing(sqlite3.connect(write_intake.store_path(vault))) as blocker, blocker:
            blocker.execute("BEGIN IMMEDIATE")
            with monkeypatch.context() as fault:
                fault.setattr(write_intake, "_STORE_TIMEOUT_SECONDS", 0)
                return release(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(write_intake_redeem, "_release", busy_at_release)
        yield


def test_a_redeem_on_another_record_that_cannot_return_its_row_says_the_other_change_may_have_landed(
    vault: Path, monkeypatch,
) -> None:
    """Defect: the retry said only that the original save is still kept, so the agent did not know that the edit
    it sent to another record may have been saved, or that sending the same redeem again reads its outcome."""
    setup_ledger_collection(vault)
    mcp = _mcp(monkeypatch)
    first = _add_ledger_row(mcp)
    second = _add_ledger_row(mcp, slug="another-note")
    ref = _keep_ledger_edit(mcp, first["id"])
    switched = _redeem(ref, {"record": second["id"], "options": None})

    with _release_fails_once(vault, monkeypatch):
        interrupted = _mcp_call(mcp, "manage_memory", switched)["error"]
    assert interrupted["code"] == "MUTATION_ACKNOWLEDGEMENT_PENDING"
    assert _rows(vault) == [("redeeming", 1, 1)]

    retried = _mcp_call(mcp, "manage_memory", switched)

    assert retried["redeemed"] == {"ref": ref, "state": "kept"}
    assert retried["committed"] is None
    assert "may have been saved" in retried["user_summary"]
    assert "same redeem" in retried["user_summary"]
    assert _rows(vault) == [("kept", 1, 1)]
    assert _ledger_rows(mcp)["another-note"]["word_count"] == 60


def test_the_sweep_returns_a_kept_row_whose_restore_failed_with_no_resend(vault: Path, monkeypatch) -> None:
    """Defect: a restore carries no content, yet only the exact redeem sent again, or a restart, ended it; until
    then every other redeem of the row answered busy."""
    mcp = _mcp(monkeypatch)
    title = "Prepared neighbouring trial"
    with pytest.raises((OpError, ValueError)) as refused:
        _send(_command("remember"), vault,
              {"title": title, "content": "# Trial\n\n## Hypothesis\n\nA bounded trial.\n",
               "note_type": "no-such-type"})
    ref = refused.value.kept["ref"]
    correction = {"note_type": "experiment", "domain": "wealth", "started": "2026-05-18",
                  "duration": "one day", "status": "draft"}
    with _release_fails_once(vault, monkeypatch):
        interrupted = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))["error"]
    assert interrupted["code"] == "MUTATION_BUSY"
    assert _rows(vault) == [("redeeming", 1, 1)]

    assert write_intake_sweep.sweep(vault) == 1

    assert _rows(vault) == [("kept", 1, 1)]
    # No other redeem of the row meets a busy answer.
    again = _mcp_call(mcp, "manage_memory", _redeem(ref, correction))
    assert again["redeemed"] == {"ref": ref, "state": "kept"}


def test_a_redeem_of_a_source_that_was_already_saved_settles_its_row_as_applied(
    vault: Path, monkeypatch,
) -> None:
    """Defect: a redeem that matched the earlier copy of its source wrote nothing, so its row went back to `kept`
    and offered the same input to be redeemed again, where a save that matches its copy is done."""
    mcp = _mcp(monkeypatch)
    source = {"title": "Quarterly figures", "content": "The sample covers one quarter.", "source_kind": "session",
              "options": {"source_identity": {"system": "fixture", "record_id": "report", "revision": "1"}}}
    created = _mcp_call(mcp, "save_source", source)
    assert created.get("capture_outcome") == "created", created
    refused = _mcp_call(mcp, "save_source", {**source, "source_kind": "no-such-kind"})
    ref = refused["error"]["kept"]["ref"]
    before = {path: path.read_bytes() for path in (vault / "Knowledge Base/Sources").rglob("*.md")}

    redeemed = _mcp_call(mcp, "manage_memory", _redeem(ref, {"source_kind": "session"}))

    assert redeemed["redeemed"] == {"ref": ref, "state": "applied"}
    assert _rows(vault) == [("applied", 1, 0)]
    assert {path: path.read_bytes() for path in (vault / "Knowledge Base/Sources").rglob("*.md")} == before


def _kept_batch(vault: Path, monkeypatch) -> tuple[object, str, list[dict]]:
    """A `bulk_upsert` of two rows refused for a blank reason, kept; the second row names a status the collection
    does not declare, so a redeem with the reason saves the first row and skips the second."""
    collection = _ledger_declaring_a_status(vault)
    _evidence(vault)
    mcp = _mcp(monkeypatch)
    rows = [{"item": ledger_item(slug="saved-note", status="draft")},
            {"item": ledger_item(slug="refused-note", status="resolved")}]
    with pytest.raises((OpError, ValueError)) as refused:
        _send(_command("record_memory"), vault, {
            "action": "bulk_upsert", "collection": collection, "rows": rows, "on_reject": "skip",
            "source": EVIDENCE, "why": " ", "expected_container_hash": _hash(vault)})
    return mcp, refused.value.kept["ref"], rows


def test_a_partial_redeem_whose_receipt_update_failed_ends_its_row_partial_when_the_redeem_is_sent_again(
    vault: Path, monkeypatch,
) -> None:
    """Defect: the retry marked the row outcome unknown, so the rows that landed and the row that did not were
    lost from its receipt, and the agent could not tell which row to send again."""
    mcp, ref, rows = _kept_batch(vault, monkeypatch)
    redeem = _redeem(ref, {"why": "Record the batch"})
    end = write_intake_redeem._end
    store = write_intake._write
    sends, failed = [], []
    invoke = writer_lease.invoke_command

    @contextmanager
    def reject_final_update(*args, **kwargs):
        with store(*args, **kwargs) as conn:
            conn.set_authorizer(
                lambda action, table, column, *_: sqlite3.SQLITE_DENY
                if (action, table, column) == (sqlite3.SQLITE_UPDATE, "intake", "finished_at")
                else sqlite3.SQLITE_OK
            )
            yield conn

    def fail_once(root, intake_id, claim, ending, **kwargs):
        if ending[1] == write_intake.INCOMPLETE_SAVE and not failed:
            failed.append(True)
            with monkeypatch.context() as fault:
                fault.setattr(write_intake, "_write", reject_final_update)
                return end(root, intake_id, claim, ending, **kwargs)
        return end(root, intake_id, claim, ending, **kwargs)

    @wraps(invoke)
    def record_send(command, *args, **kwargs):
        if command.name == "record_memory":
            sends.append(command.name)
        return invoke(command, *args, **kwargs)

    monkeypatch.setattr(write_intake_redeem, "_end", fail_once)
    monkeypatch.setattr(writer_lease, "invoke_command", record_send)

    interrupted = _mcp_call(mcp, "manage_memory", redeem)["error"]
    assert interrupted["code"] == "MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN"
    assert _rows(vault) == [("redeeming", 1, 1)]

    recovered = _mcp_call(mcp, "manage_memory", redeem)

    assert recovered["redeemed"] == {"ref": ref, "state": "failed"}
    assert recovered["unapplied"] == {"count": 1, "positions": [1]}
    assert sends == ["record_memory"]
    row = write_intake.read(vault, ref)["queued_write"]
    assert row["state"] == "failed" and row["error"]["code"] == "SAVE_INCOMPLETE"
    assert row["error"]["unapplied"] == {"count": 1, "positions": [1]}
    assert row["arguments"]["rows"] == rows


@pytest.mark.parametrize("rows_overridden", [False, True], ids=["same-rows", "other-rows"])
def test_a_partial_redeem_says_when_its_positions_count_rows_the_overrides_changed(
    vault: Path, monkeypatch, rows_overridden: bool,
) -> None:
    """Defect: the row kept the rows as first sent, while `unapplied` counted the rows of the redeem's call, so a
    position named a different row than the one the row kept at that place."""
    mcp, ref, rows = _kept_batch(vault, monkeypatch)
    overrides = {"why": "Record the batch"}
    if rows_overridden:
        overrides["rows"] = [rows[1], {"item": ledger_item(slug="third-note", status="draft")}]

    failed = _mcp_call(mcp, "manage_memory", _redeem(ref, overrides))

    assert failed["redeemed"] == {"ref": ref, "state": "failed"}
    assert failed["unapplied"] == {"count": 1, "positions": [0 if rows_overridden else 1]}
    remediation = write_intake.read(vault, ref)["queued_write"]["error"]["remediation"]
    assert ("the rows or files that the redeem sent" in remediation) is rows_overridden


def _redeem_and_die(vault: Path, cut: str, ref: str, overrides: dict | None = None) -> None:
    """Redeem `ref` in its own process, which exits at `cut` without answering."""
    stopped = subprocess.run(
        [sys.executable, "-c", _REDEEM_THEN_DIE, str(vault), cut, ref,
         json.dumps({"note_type": None} if overrides is None else overrides)],
        capture_output=True, text=True, check=False, timeout=120,
        env={**os.environ, "PYTHONPATH": str(Path.cwd() / "src"),
             "EVERMATTER_WRITER_LEASE_STATE_DIR": str(writer_lease.get_manager().config.state_dir)},
    )
    assert stopped.returncode == 70, stopped.stdout + stopped.stderr


def _ending(vault: Path) -> tuple:
    """The only row's state, outcome and whether it still holds its arguments."""
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        ((state, outcome, holds),) = conn.execute(
            "SELECT state, outcome, arguments IS NOT NULL FROM intake").fetchall()
    return state, json.loads(outcome) if outcome else None, bool(holds)


@pytest.mark.parametrize(
    ("cut", "ending"),
    [
        ("before_claim", ("kept", None, True)),
        ("canonical_commit_started", ("failed", {"swept": True, "outcome_unknown": True}, True)),
        ("commit_receipt_written", ("applied", {"swept": True, "committed": True}, False)),
    ],
)
def test_a_redeem_whose_process_died_ends_by_its_phase_and_its_claim(
    vault: Path, cut: str, ending: tuple
) -> None:
    """Defect: a redeem whose process died left its row `redeeming`, so every later redeem
    answered busy and the save was never sent or settled."""
    ref = _kept_remember(vault, 63)
    _redeem_and_die(vault, cut, ref)

    assert write_intake_sweep.sweep(vault) == 1

    state, outcome, holds = _ending(vault)
    if cut == "commit_receipt_written":  # the claim kept the reply before the receipt, so the row names its page
        assert (outcome.pop("redeemed"), outcome.pop("path")) == (
            {"ref": ref, "state": "applied"}, "Knowledge Base/Notes/Insights/queued-save-63.md")
        outcome = {key: outcome[key] for key in ending[1]}
    assert (state, outcome, holds) == ending


def test_a_claimed_redeem_whose_claim_expired_waits_for_the_owner(vault: Path) -> None:
    """Defect: a redeem that ran and whose claim was pruned went back to `kept`, so a second
    redeem could write the save twice."""
    ref = _kept_remember(vault, 64)
    _redeem_and_die(vault, "canonical_commit_started", ref)
    with sqlite3.connect(write_intake.store_path(vault)) as conn:
        (claim,) = conn.execute("SELECT redeem_key FROM intake").fetchone()
    with writer_lease.get_manager().idempotency._connect() as conn:  # noqa: SLF001
        conn.execute("DELETE FROM mutations WHERE key = ?", (claim,))  # retention pruned it

    assert write_intake_sweep.sweep(vault) == 1

    assert _ending(vault) == ("failed", {"swept": True, "outcome_unknown": True}, True)
    with pytest.raises(OpError) as refused:
        _send(_command("triage_memory"), vault, {"ref": ref, "action": "redeem-save"})
    assert refused.value.code == "KEPT_SAVE_NEEDS_OWNER"


def test_a_redeem_that_still_runs_is_left_alone(vault: Path, monkeypatch) -> None:
    """Defect: a sweep that took a live redeem with no claim yet for a dead one returned its row to
    `kept`, so a second redeem could send the same save while the first still ran."""
    ref = _kept_remember(vault, 65)
    entered, release = threading.Event(), threading.Event()
    merged_call = write_intake_redeem._merged_call  # noqa: SLF001

    def hold_before_the_claim(*args, **kwargs):
        entered.set()
        assert release.wait(30)
        return merged_call(*args, **kwargs)

    monkeypatch.setattr(write_intake_redeem, "_merged_call", hold_before_the_claim)
    redeem = {"ref": ref, "action": "redeem-save", "overrides": {"note_type": None}}
    running = threading.Thread(target=_send, args=(_command("triage_memory"), vault, redeem),
                               daemon=True)
    running.start()
    try:
        assert entered.wait(30)
        assert write_intake_sweep.sweep(vault) == 0
        assert _ending(vault)[0] == kept.REDEEMING
    finally:
        release.set()
        running.join(30)
    assert _ending(vault)[0] == write_intake.APPLIED


def test_a_redeem_that_committed_and_lost_its_reply_ends_applied_and_its_resend_writes_nothing(
    vault: Path, monkeypatch,
) -> None:
    """Defect: a redeem whose save committed and then lost its reply ended `MUTATION_OUTCOME_UNKNOWN`, so a save that
    had landed waited for the owner, and the agent was told nobody knew whether it was saved."""
    ref = _kept_remember(vault, 66)
    persist = writer_lease.IdempotencyStore._persist_canonically_committed  # noqa: SLF001
    lost = []

    def lose_the_terminal(self, *args, **kwargs):
        if not lost:
            lost.append(True)
            raise sqlite3.OperationalError("disk I/O error")
        return persist(self, *args, **kwargs)

    monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", lose_the_terminal)
    redeem = {"ref": ref, "action": "redeem-save", "overrides": {"note_type": None}}

    first = _send(_command("triage_memory"), vault, redeem)
    again = _send(_command("triage_memory"), vault, redeem)

    assert lost == [True]
    assert first["redeemed"] == {"ref": ref, "state": "applied"} and first["committed"] is True
    assert again["redeemed"] == first["redeemed"]
    assert _rows(vault) == [("applied", 1, 0)]
    assert len(_pages_titled(vault, "Queued save 66")) == 1


@pytest.mark.parametrize("reply_lost", [False, True], ids=["answered", "reply-lost"])
def test_the_same_save_sent_again_after_its_redeem_landed_is_answered_with_that_save(
    vault: Path, managers, drainer, monkeypatch, reply_lost: bool,
) -> None:
    """Defect: a redeem filed its save under the redeem's own key only, so the agent that then sent the corrected
    save as an ordinary call in the same session saved a second copy of the page."""
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "session:meadow")
    mcp = _mcp(monkeypatch)
    corrected = {"title": "Meadow notes", "unlinked_reason": "a first note about the meadow",
                 "content": "# Meadow notes\n\n## Observations\n\n"
                            "- [operating constraint] The north meadow floods in spring #reliability\n"}
    ref = _mcp_call(mcp, "create_note", {**corrected, "note_type": "no-such-type"})["error"]["kept"]["ref"]
    if reply_lost:
        persist = writer_lease.IdempotencyStore._persist_canonically_committed  # noqa: SLF001

        def lose_the_terminal(self, *args, **kwargs):
            monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", persist)
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(writer_lease.IdempotencyStore, "_persist_canonically_committed", lose_the_terminal)
    redeemed = _mcp_call(mcp, "manage_memory", _redeem(ref, {"note_type": None}))

    again = _mcp_call(mcp, "create_note", corrected)

    assert redeemed["redeemed"] == {"ref": ref, "state": "applied"}
    assert again["queued_write"] == {"ref": ref, "state": "applied", "status": write_intake.COMMITTED}
    assert len(_pages_titled(vault, "Meadow notes")) == 1


def test_a_redeem_that_died_after_a_partial_save_ends_incomplete_naming_the_row_it_left_out(
    vault: Path, monkeypatch,
) -> None:
    """Defect: the sweep read a completed claim that left a row unapplied as an unknown outcome, so the saved row
    and the refused row were both lost from the receipt."""
    _mcp, ref, rows = _kept_batch(vault, monkeypatch)
    _redeem_and_die(vault, "terminal_persisted", ref, {"why": "Record the batch"})

    assert write_intake_sweep.sweep(vault) == 1

    row = write_intake.read(vault, ref)["queued_write"]
    assert row["state"] == "failed" and row["error"]["code"] == "SAVE_INCOMPLETE"
    assert row["error"]["unapplied"] == {"count": 1, "positions": [1]}
    assert row["arguments"]["rows"] == rows


@pytest.mark.parametrize("lost", ["_persist_canonically_committed", "_persist_completed_from_canonical"])
def test_a_partial_redeem_whose_result_was_lost_never_reads_as_saved_and_keeps_its_rows(
    vault: Path, monkeypatch, lost: str,
) -> None:
    """Defect: a redeem that saved one row and skipped the other lost its result, then answered "Saved" and ended
    applied with its rows cleared, so the skipped row could never be corrected and sent again."""
    mcp, ref, rows = _kept_batch(vault, monkeypatch)
    persist = getattr(writer_lease.IdempotencyStore, lost)

    def lose_the_result_once(self, *args, **kwargs):
        monkeypatch.setattr(writer_lease.IdempotencyStore, lost, persist)
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(writer_lease.IdempotencyStore, lost, lose_the_result_once)

    answer = _mcp_call(mcp, "manage_memory", _redeem(ref, {"why": "Record the batch"}))

    assert "redeemed" not in answer and "error" in answer
    row = write_intake.read(vault, ref)["queued_write"]
    assert row["state"] != "applied"
    assert row["arguments"]["rows"] == rows


def test_a_partial_redeem_that_failed_after_its_commit_never_ends_applied(vault: Path, monkeypatch) -> None:
    """Defect: a bulk upsert that skipped a row and then failed after its commit had no result to name the skipped
    row, yet its redeem ended applied with its rows cleared."""
    mcp, ref, rows = _kept_batch(vault, monkeypatch)
    upsert = records.bulk_upsert_records

    def commit_then_fail(*args, **kwargs):
        upsert(*args, **kwargs)
        raise OSError("the index refresh failed")

    monkeypatch.setattr(records, "bulk_upsert_records", commit_then_fail)

    answer = _mcp_call(mcp, "manage_memory", _redeem(ref, {"why": "Record the batch"}))

    assert "redeemed" not in answer and "error" in answer
    row = write_intake.read(vault, ref)["queued_write"]
    assert row["state"] != "applied"
    assert row["arguments"]["rows"] == rows


def _unknown_redeem_row(vault: Path, number: int, claim: str) -> str:
    """A redeem's row that ended failed with an unknown outcome, naming the claim its merged call took."""
    principal = write_intake.principal_record(local_owner_principal(surface="mcp"))
    unknown = kept.keep(
        vault,
        kept.Attempt(
            command="remember", arguments=_remember_kwargs(vault, number), form="leaf", principal=principal,
            surface=None, scope=write_intake_access.recorded_scope(principal), error_code=kept.OUTCOME_UNKNOWN,
            error={"code": kept.OUTCOME_UNKNOWN, "message": "the save may have landed"},
            state=write_intake.FAILED, outcome={"outcome_unknown": True}, ending=True,
        ),
    )
    with closing(sqlite3.connect(write_intake.store_path(vault))) as conn, conn:
        conn.execute("UPDATE intake SET redeem_key = ? WHERE id = ?", (claim, unknown.intake_id))
    return write_intake.ref_for(unknown.intake_id)


def _store_claim(key: str, state: str, result: bytes | None) -> None:
    store = writer_lease.get_manager().idempotency
    with store._connect() as conn:  # noqa: SLF001 - a claim as an earlier redeem left it
        conn.execute("INSERT INTO mutations (key, digest, state, result, updated_at, owner, attempt_id) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (key, "0" * 64, state, result, store.clock(), store.owner_id, "attempt-still-running"))


def test_the_sweep_settles_an_unknown_redeem_by_its_claim_and_leaves_a_running_claim_unknown(vault: Path) -> None:
    """Defect: a redeem row marked unknown stayed unknown after its claim recorded how the save ended, so a saved
    page waited for the owner and a refused save could not be corrected and sent again."""
    kwargs = _remember_kwargs(vault, 67)
    _send(_command("remember"), vault, {**kwargs, "idempotency_key": "earlier-redeem"}, scope=None)
    completed = writer_lease.explicit_claim_key(vault, "earlier-redeem", None)
    applied = _unknown_redeem_row(vault, 67, completed)
    refusal = {"code": "INVALID_NOTE_TYPE", "message": "the note type is not declared", "committed": False}
    _store_claim("explicit:refused-redeem", "refused", json.dumps(refusal).encode())
    refused = _unknown_redeem_row(vault, 68, "explicit:refused-redeem")
    _store_claim("explicit:running-redeem", "executing", None)
    running = _unknown_redeem_row(vault, 69, "explicit:running-redeem")

    assert write_intake_sweep.sweep(vault) == 2

    assert write_intake.read(vault, applied)["queued_write"]["state"] == "applied"
    returned = write_intake.read(vault, refused)["queued_write"]
    assert returned["state"] == "kept" and returned["error"]["code"] == "INVALID_NOTE_TYPE"
    still = write_intake.read(vault, running)["queued_write"]
    assert still["state"] == "failed" and still["error"]["code"] == kept.OUTCOME_UNKNOWN
    assert len(_pages_titled(vault, "Queued save 67")) == 1


def test_the_sweep_returns_an_unknown_redeem_that_wrote_nothing_and_stops_reading_a_gone_claim(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: a redeem whose claim proved it wrote nothing stayed "outcome unknown", and one whose claim was gone was
    read again on every pass for as long as its row lived, each read taking the claim store's write lock. The
    returned row states why it was not saved, so the notice never words it as a refusal."""
    _store_claim("explicit:no-write-redeem", "completed", pickle.dumps({"status": "unchanged", "mutated": False}))
    wrote_nothing = _unknown_redeem_row(vault, 70, "explicit:no-write-redeem")
    gone = _unknown_redeem_row(vault, 71, "explicit:expired-redeem")
    reads = []
    read_claim = writer_lease.IdempotencyStore.dead_redeem_claim

    def counted(store, key, evidence, **options):  # noqa: ANN001, ANN003, ANN202
        reads.append(key)
        return read_claim(store, key, evidence, **options)

    monkeypatch.setattr(writer_lease.IdempotencyStore, "dead_redeem_claim", counted)

    assert write_intake_sweep.sweep(vault) == 1
    write_intake_sweep.sweep(vault)

    returned = write_intake.read(vault, wrote_nothing)["queued_write"]
    assert returned["state"] == "kept"
    assert returned["error"]["code"] == write_intake_settle.NOT_LANDED_CODE and returned["error"]["remediation"]
    still = write_intake.read(vault, gone)["queued_write"]
    assert still["state"] == "failed" and still["error"]["code"] == kept.OUTCOME_UNKNOWN
    assert reads.count("explicit:expired-redeem") == 1
