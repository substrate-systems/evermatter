"""A save that declares new fields ends as its row's save ends.

Defect: the fields commit before the row, and that commit alone settled the save. A row that its save refused was
reported as saved, directly as an uncertain commit and through the busy intake as applied, and its input was dropped.
"""

from __future__ import annotations

import pytest
import test_collection_store_service
from test_collection_store_service import (
    CID,
    LATER,
    OTHER,
    _store_thread_held_with_intake_on,
    _until,
    call,
)
from test_snapshot_checks import _busy_save, _queued, _row, _save_in_flight

from evermatter import record_memory, write_intake
from evermatter.cli_ops import OpError

service = test_collection_store_service.service

# Each case: the save with its new field, the same save without it (which the commit refuses as it stands), the code.
CASES = {
    # The id is stale and only `count` moved, so the edit applies to the current version and its title is refused.
    "stale id, value refused": (
        {"action": "update", "changes": {"title": 7.5, "colour": "red"}},
        {"action": "update", "changes": {"title": 7.5}},
        "SCHEMA_FIELD_TYPE",
    ),
    "stale id, moved field": (
        {"action": "update", "changes": {"count": "x", "colour": "red"}},
        {"action": "update", "changes": {"count": "x"}},
        "STALE_ITEM",
    ),
    "current id, value refused": (
        {"action": "update", "changes": {"count": "x", "colour": "red"}},
        {"action": "update", "changes": {"count": "x"}},
        "SCHEMA_FIELD_TYPE",
    ),
    "add, value refused": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "count": "x", "colour": "red"}},
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "count": "x"}},
        "SCHEMA_FIELD_TYPE",
    ),
}


def _calls(root, case: str) -> tuple[dict, dict, str]:
    """The save with `new_fields`, the save without the new field, and the code that the commit gives."""
    adding, plain, code = CASES[case]
    common = {"collection": CID, "why": "edit it"}
    if plain["action"] == "update":
        row_id = _row(root)["id"]
        if case.startswith("stale"):
            call(root, "record_memory", action="update", collection=CID, item_id=row_id, changes={"count": 7},
                 why="count it")
        common["item_id"] = row_id
    return {**common, **adding, "new_fields": ["colour"]}, {**common, **plain}, code


def _rows(root) -> list[dict]:
    rows = call(root, "record_memory", action="query", collection=CID)["rows"]
    return sorted(({key: row.get(key) for key in ("id", "title", "count", "colour")} for row in rows),
                  key=lambda row: row["id"])


def _manifest_hash(root) -> str:
    """The version of the collection's manifest, read from the store: it moves with every field declared."""
    return call(root, "record_memory", action="inspect", collection=CID)["lifecycle_guards"]["expected_manifest_hash"]


def _assert_refused_as_the_commit_refuses(root, refusal: OpError, plain: dict, code: str) -> None:
    with pytest.raises(OpError) as committed:
        call(root, "record_memory", **plain)
    assert refusal.code == committed.value.code == code
    assert refusal.message == committed.value.message


@pytest.mark.parametrize("case", list(CASES))
def test_a_save_whose_row_its_commit_refuses_is_refused_and_kept_before_it_declares_a_field(service, case):
    root = service.root
    adding, plain, code = _calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)
    write_intake.start(root)
    try:
        with pytest.raises(OpError) as refused:
            _busy_save(root, "record_memory", **adding)
    finally:
        write_intake.stop(root)

    assert refused.value.details.get("committed") is not True
    assert refused.value.kept is not None
    assert _rows(root) == before
    assert _manifest_hash(root) == declared
    _assert_refused_as_the_commit_refuses(root, refused.value, plain, code)


@pytest.mark.parametrize("case", list(CASES))
def test_a_busy_save_whose_row_its_commit_refuses_is_refused_at_once_and_kept(service, monkeypatch, case):
    root = service.root
    adding, plain, code = _calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            with pytest.raises(OpError) as busy:
                _busy_save(root, "record_memory", **adding)
            assert _queued(root) == []
    finally:
        write_intake.stop(root)

    assert busy.value.kept is not None
    assert _rows(root) == before
    assert _manifest_hash(root) == declared
    _assert_refused_as_the_commit_refuses(root, busy.value, plain, code)


@pytest.fixture
def unchecked_rows(monkeypatch):
    """Turn off the check before the fields, so that only the row's commit refuses the row."""
    monkeypatch.setattr(record_memory, "_refuse_row_save", lambda *_arguments: None)
    monkeypatch.setattr(record_memory, "_declared_by_call", lambda *_arguments: (None, None))


def test_a_row_that_only_its_commit_refuses_ends_the_save_as_that_refusal_not_as_saved(service, unchecked_rows):
    root = service.root
    adding, _plain, code = _calls(root, "current id, value refused")
    before, declared = _rows(root), _manifest_hash(root)

    with pytest.raises(OpError) as refused:
        _busy_save(root, "record_memory", **adding)

    assert refused.value.code == code
    assert refused.value.details.get("committed") is not True
    assert refused.value.details["held"]["held_id"]  # The row's own commit keeps it as a held candidate.
    assert _rows(root) == before
    assert _manifest_hash(root) != declared  # Only the row's commit refused it, after the fields were declared.


def test_a_queued_save_whose_row_only_its_commit_refuses_fails_with_its_input_kept(
        service, monkeypatch, unchecked_rows):
    root = service.root
    adding, _plain, code = _calls(root, "add, value refused")
    before, declared = _rows(root), _manifest_hash(root)
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            receipt = _busy_save(root, "record_memory", **adding)
        assert receipt["state"] == "queued"
        ref = receipt["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] in ("applied", "failed"))
        outcome = write_intake.read(root, ref=ref)["queued_write"]
    finally:
        write_intake.stop(root)

    assert outcome["state"] == "failed"
    assert outcome["error"]["code"] == code
    assert outcome.get("committed") is not True
    assert outcome["arguments"]["item"] == adding["item"]
    assert _rows(root) == before
    assert _manifest_hash(root) != declared  # The fields committed first; the save still failed.


def test_a_stale_edit_that_adds_a_field_beside_an_unmoved_one_applies_and_reads_back(service):
    root = service.root
    named = _row(root)["id"]
    call(root, "record_memory", action="update", collection=CID, item_id=named, changes={"count": 7}, why="count it")

    applied = _busy_save(root, "record_memory", action="update", collection=CID, item_id=named,
                         changes={"title": "Recoloured", "colour": "red"}, new_fields=["colour"], why="colour it")

    assert applied["applied_to_current"]["named_id"] == named
    assert applied["added_fields"] == {"colour": "string"}
    (row,) = _rows(root)
    assert (row["title"], row["count"], row["colour"]) == ("Recoloured", 7, "red")
