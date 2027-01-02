"""A busy save on a served store gets the refusal that the store's last commit already proves.

Before a Records or Planning save that the store owns runs, the served snapshot decides an
undeclared field, a row that it does not hold and a stated version that it shows changed. The save
is refused at once with its input kept, unless another open save could change that answer (OpenSpec
keep-every-write-attempt, task 4.1).
"""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager

import pytest
import test_collection_store_service
from test_collection_store_service import (
    CID,
    LATER,
    OTHER,
    OWNER,
    RELEASE_PLAN,
    ROW,
    _create_release_plan_with_effort,
    _store_thread_held_with_intake_on,
    call,
    titles,
)
from test_write_no_loss import _kept_rows

from evermatter import commands, page_ids, save_answer, write_intake, writer_lease
from evermatter.cli_ops import OpError
from evermatter.governance.principal import request_scope

service = test_collection_store_service.service
#: The key of a row that the test itself adds, so its store keeps the version that added it.
ADDED = "55555555-5555-4555-8555-555555555555"


def _command(name: str):
    return next(command for command in commands.product_commands_for("mcp") if command.name == name)


def _busy_save(root, tool: str, **arguments):
    """Send an agent's save with a retry identity."""
    with request_scope(OWNER):
        return writer_lease.invoke_command(
            _command(tool), root, implicit_idempotency_scope="principal:session-b", **arguments)


@contextmanager
def _save_in_flight(tool: str, **arguments):
    """Another request's save that has entered and not yet answered, listed as the seam lists it."""
    entered, answered = threading.Event(), threading.Event()

    def request() -> None:
        with save_answer.listed(save_answer.entry_for(_command(tool), arguments)):
            entered.set()
            answered.wait(10)

    thread = threading.Thread(target=request, daemon=True)
    thread.start()
    assert entered.wait(5)
    try:
        yield
    finally:
        answered.set()
        thread.join(10)


def _queued(root) -> list[dict]:
    return [item for item in write_intake.read(root)["items"] if item["state"] == "queued"]


def _row(root) -> dict:
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    return row


def test_an_unknown_field_beside_a_save_in_flight_is_refused_at_once_and_kept(
        service, monkeypatch):
    """Defect: a field that the collection never declared queued behind a busy store and failed
    only at its replay."""
    root = service.root
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", action="append", collection=CID,
                           item={"title": "Mood", "colour": "red"}, why="record the mood")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == "SCHEMA_UNKNOWN_FIELD"
    assert refused.value.kept is not None
    kept_items = [row["arguments"]["item"] for row in _kept_rows(root)]
    assert kept_items == [{"title": "Mood", "colour": "red"}]
    assert titles(root, CID) == ["Canonical"]


@pytest.mark.parametrize("labelled_before", [False, True], ids=["without the field", "with the field"])
def test_a_label_does_not_hide_an_unknown_field_beside_a_save_in_flight(service, monkeypatch, labelled_before):
    """`add_record` names the label in `new_fields`, and such a save was not checked as the plain one that it is."""
    root = service.root
    labelled = {"action": "append", "collection": CID, "new_fields": ["sensitivity"], "why": "record the mood"}
    if labelled_before:
        call(root, "record_memory", **labelled, item={"title": "Before", "sensitivity": ["health"]})
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", **labelled,
                           item={"title": "Mood", "colour": "red", "sensitivity": ["health"]})
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == "SCHEMA_UNKNOWN_FIELD" and refused.value.details["field"] == "colour"


def test_a_missing_required_field_beside_a_save_in_flight_gets_the_commit_refusal_at_once(
        service, monkeypatch):
    """The busy check and the commit build the refusal from one declaration, so both say what to ask for."""
    root = service.root
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as busy:
                _busy_save(root, "record_memory", action="append", collection=CID,
                           item={"count": 3}, why="count it")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)
    with pytest.raises(OpError) as committed:
        _busy_save(root, "record_memory", action="append", collection=CID, item={"count": 4}, why="count again")

    assert busy.value.kept is not None
    assert (busy.value.code, busy.value.message, busy.value.remediation) == (
        committed.value.code, committed.value.message, committed.value.remediation)
    assert busy.value.message == "required field is missing: title (type string)"


def test_a_save_in_flight_that_adds_the_field_lets_a_save_that_uses_it_queue(
        service, monkeypatch):
    """The add in flight declares the field before the later save replays, so refusing the later
    one would refuse a save that can commit."""
    root = service.root
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID,
                item={"title": "First mood", "colour": "blue"}, new_fields=["colour"],
                why="record the first mood"):
            receipt = _busy_save(root, "record_memory", action="append", collection=CID,
                                 item={"title": "Mood", "colour": "red"}, why="record the mood")
    finally:
        write_intake.stop(root)

    assert receipt["state"] == "queued"


@pytest.mark.parametrize(("changes", "deleted", "field"), [
    pytest.param({"count": 3}, ["colour"], "colour", id="an undeclared name beside a change"),
    pytest.param({}, ["colour"], "colour", id="an undeclared name alone"),
    pytest.param({}, ["title"], "title", id="a required name alone"),
    pytest.param({"count": 3}, ["title"], "title", id="a required name beside a change"),
])
def test_a_deletion_the_commit_refuses_is_refused_at_once_beside_a_save_in_flight(
        service, monkeypatch, changes, deleted, field):
    """Defect: a delete_fields name that the collection does not declare, or that it requires, queued
    behind a busy store and failed only at its replay, with or without a change beside it."""
    root = service.root
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    call_arguments = {"action": "update", "collection": CID, "item_id": row["id"], "changes": changes or None,
                      "delete_fields": deleted, "why": "remove a column"}
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as busy:
                _busy_save(root, "record_memory", **call_arguments)
            assert _queued(root) == []
    finally:
        write_intake.stop(root)
    with pytest.raises(OpError) as committed:
        _busy_save(root, "record_memory", **call_arguments)

    assert busy.value.kept is not None
    assert busy.value.details["field"] == field
    assert (busy.value.code, busy.value.message, busy.value.remediation) == (
        committed.value.code, committed.value.message, committed.value.remediation)


def test_a_deletion_of_a_declared_optional_field_queues_beside_a_save_in_flight(service, monkeypatch):
    """The check refuses only what the declaration proves: a declared optional name still saves."""
    root = service.root
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            receipt = _busy_save(root, "record_memory", action="update", collection=CID, item_id=row["id"],
                                 delete_fields=["count"], why="remove a column")
    finally:
        write_intake.stop(root)

    assert receipt["state"] == "queued"


@pytest.mark.parametrize("spelling", ["row id", "json text"])
def test_an_edit_of_a_row_the_snapshot_lacks_is_refused_at_once_and_kept(
        service, monkeypatch, spelling):
    root = service.root
    item_id = (page_ids.part_id(LATER, "1") if spelling == "row id"
               else json.dumps({"record_id": LATER, "item_version": "1"}))
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", action="update", collection=CID,
                           item_id=item_id, changes={"count": 3}, why="count it")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == "ITEM_NOT_FOUND"
    assert refused.value.kept is not None


def test_a_stated_version_the_snapshot_shows_changed_is_refused_at_once_with_the_current_id(
        service, monkeypatch):
    root = service.root
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", action="update", collection=CID,
                           item_id=page_ids.part_id(ROW, "an earlier version"),
                           changes={"count": 3}, why="count it")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == "STALE_ITEM"
    assert refused.value.details["current_id"] == row["id"]
    assert refused.value.kept is not None


def test_an_edit_by_an_id_made_stale_by_another_field_lands_on_the_served_store_and_says_so(service):
    """The served write path keeps what the leaf says of the applied edit, and the receipt's named version."""
    root = service.root
    view = call(root, "record_memory", action="query", collection=CID)
    (row,) = view["rows"]
    moved = call(root, "record_memory", action="update", collection=CID, item_id=row["id"],
                 changes={"title": "Retitled"}, why="retitle it")

    applied = call(root, "record_memory", action="update", collection=CID, item_id=row["id"],
                   changes={"count": 3}, why="count it")

    assert applied["applied_to_current"]["named_id"] == row["id"]
    assert applied["applied_to_current"]["applied_id"] == moved["id"]
    assert page_ids.part_id(ROW, applied["named_item_hash"]) == row["id"]


def test_a_held_edit_resumed_as_a_removal_by_a_stale_id_lands_when_only_another_field_moved(service):
    """Defect: a resumed edit runs beside the store thread, where a stale id was refused before its fields were read."""
    root = service.root
    call(root, "record_memory", action="update", collection=CID, item_id=_row(root)["id"], changes={"count": 2},
         why="count it")
    named = _row(root)["id"]
    arguments = {"action": "update", "collection": CID, "item_id": named, "why": "edit it"}
    with pytest.raises(OpError) as invalid:
        call(root, "record_memory", **arguments, changes={"count": "many"})
    moved = call(root, "record_memory", **arguments, changes={"title": "Retitled"})

    applied = call(root, "record_memory", **arguments, held=invalid.value.details["held"]["held_id"],
                   delete_fields=["count"])

    assert (applied["applied_to_current"]["named_id"], applied["applied_to_current"]["applied_id"]) == (named, moved["id"])
    after = _row(root)
    assert (after["title"], after.get("count")) == ("Retitled", None)


@pytest.mark.parametrize("arguments", [{"changes": {"count": 3}}, {"delete_fields": ["count"]}], ids=["sets", "removes"])
def test_a_stale_id_whose_row_moved_only_in_other_fields_queues_behind_a_busy_store(service, monkeypatch, arguments):
    """Defect: a busy edit by an id that a change to other fields made stale was refused at once, though the save
    applies it to the row's current version."""
    root = service.root
    view = call(root, "record_memory", action="query", collection=CID)
    (row,) = view["rows"]
    call(root, "record_memory", action="update", collection=CID, item_key=ROW, changes={"title": "Retitled"},
         expected_container_hash=view["snapshot"], expected_item_version=row["item_version"], why="retitle it")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            receipt = _busy_save(root, "record_memory", action="update", collection=CID, item_id=row["id"],
                                 why="count it", **arguments)
    finally:
        write_intake.stop(root)

    assert receipt["state"] == "queued"


@pytest.mark.parametrize("moved", [False, True], ids=["unchanged", "moved"])
def test_a_busy_edit_by_key_takes_the_same_check_as_the_commit(service, monkeypatch, moved):
    """A busy edit that names its row by key queues while nothing that it writes changed since the row was added."""
    root = service.root
    call(root, "record_memory", action="append", collection=CID, item={"title": "Panels", "count": 1},
         item_key=ADDED, why="record the delivery")
    arguments = {"action": "update", "collection": CID, "item_id": ADDED, "changes": {"count": 3}, "why": "count it"}
    if moved:
        call(root, "record_memory", **{**arguments, "changes": {"count": 2}})
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            if moved:
                with pytest.raises(OpError) as busy:
                    _busy_save(root, "record_memory", **arguments)
                assert busy.value.code == "ITEM_ID_IS_KEY" and busy.value.details["moved_fields"] == ["count"]
                assert _queued(root) == []
            else:
                assert _busy_save(root, "record_memory", **arguments)["state"] == "queued"
    finally:
        write_intake.stop(root)


@pytest.mark.parametrize("resumed", [False, True], ids=["plain", "held"])
def test_a_busy_removal_by_a_stale_id_is_refused_when_the_field_moved(service, monkeypatch, resumed):
    """A busy edit that only removes fields, or that resumes a held removal, takes the same check as the commit."""
    root = service.root
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    arguments = {"action": "update", "collection": CID, "item_id": row["id"], "why": "edit it"}
    edit = {"delete_fields": ["count"]}
    if resumed:
        with pytest.raises(OpError) as invalid:
            call(root, "record_memory", **arguments, changes={"title": 7.5}, **edit)
        edit = {"changes": {"title": "Third title"}, "held": invalid.value.details["held"]["held_id"]}
    call(root, "record_memory", **arguments, changes={"count": 7})
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            with pytest.raises(OpError) as busy:
                _busy_save(root, "record_memory", **arguments, **edit)
            assert _queued(root) == []
    finally:
        write_intake.stop(root)
    with pytest.raises(OpError) as committed:
        call(root, "record_memory", **arguments, **edit)

    assert busy.value.code == committed.value.code == "STALE_ITEM"
    assert busy.value.details["moved_fields"] == committed.value.details["moved_fields"] == ["count"]
    assert busy.value.message == committed.value.message


@pytest.mark.parametrize("arguments, code", [
    ({"changes": {"colour": "red"}}, "SCHEMA_UNKNOWN_FIELD"),
    ({"changes": {"count": "not a number"}}, "SCHEMA_FIELD_TYPE"),
    ({"changes": {"title": "Third title"}}, "STALE_ITEM"),
    ({"changes": {"title": "Third title", "colour": "red"}, "new_fields": ["colour"]}, "STALE_ITEM"),
])
def test_a_busy_edit_by_a_stale_id_gets_the_refusal_that_the_save_would_get(service, monkeypatch, arguments, code):
    """Defect: a busy edit by a stale id that the save could apply was queued without a check of its values, so a value
    that the commit refuses was reported as accepted."""
    root = service.root
    (row,) = call(root, "record_memory", action="query", collection=CID)["rows"]
    call(root, "record_memory", action="update", collection=CID, item_id=row["id"], changes={"title": "Retitled"},
         why="retitle it")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            with pytest.raises(OpError) as busy:
                _busy_save(root, "record_memory", action="update", collection=CID, item_id=row["id"], why="edit it",
                           **arguments)
            assert _queued(root) == []
    finally:
        write_intake.stop(root)
    with pytest.raises(OpError) as committed:
        call(root, "record_memory", action="update", collection=CID, item_id=row["id"], why="edit it", **arguments)

    assert busy.value.code == committed.value.code == code
    assert busy.value.message == committed.value.message


def test_a_stated_version_queues_when_a_save_in_flight_edits_the_row(service, monkeypatch):
    """The save in flight moves the row's version, so the current id that a refusal would name is
    not known yet."""
    root = service.root
    view = call(root, "record_memory", action="query", collection=CID)
    (row,) = view["rows"]
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="update", collection=CID, item_key=ROW,
                changes={"count": 2}, expected_container_hash=view["snapshot"],
                expected_item_version=row["item_version"], why="count it"):
            receipt = _busy_save(root, "record_memory", action="update", collection=CID,
                                 item_id=page_ids.part_id(ROW, "an earlier version"),
                                 changes={"count": 3}, why="count it again")
    finally:
        write_intake.stop(root)

    assert receipt["state"] == "queued"


def test_a_plan_item_the_snapshot_lacks_is_refused_at_once_and_kept(service, monkeypatch):
    root = service.root
    _create_release_plan_with_effort(root)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "plan_memory", action="update", collection=RELEASE_PLAN,
                           item_id=page_ids.part_id(LATER, "1"), changes={"title": "Ship it"},
                           why="rename it")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == "ITEM_NOT_FOUND"
    assert refused.value.kept is not None


def test_with_the_synchronous_answer_on_a_save_beside_one_in_flight_gets_its_refusal_not_busy(
        service, monkeypatch):
    """Under the answer budget a save never queues: without the check it waited out the budget and
    answered busy, so the agent resent a call that could never commit."""
    root = service.root
    monkeypatch.setenv("EVERMATTER_SYNCHRONOUS_SAVE_ANSWER", "1")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", action="append", collection=CID,
                           item={"title": "Mood", "colour": "red"}, why="record the mood")
    finally:
        write_intake.stop(root)

    assert refused.value.code == "SCHEMA_UNKNOWN_FIELD"
    assert refused.value.kept is not None


def test_a_busy_cloud_save_defers_snapshot_checks_to_the_writer(service, monkeypatch):
    """With Cloud snapshot checks off, an undeclared field does not cause a preflight refusal."""
    root = service.root
    monkeypatch.setenv("EVERMATTER_CLOUD_CELL", "1")
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                why="record another row"):
            with pytest.raises(OpError) as refused:
                _busy_save(root, "record_memory", action="append", collection=CID,
                           item={"title": "Mood", "colour": "red"}, why="record the mood")
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert refused.value.code == save_answer.BUSY_CODE
    assert refused.value.details["committed"] is False
