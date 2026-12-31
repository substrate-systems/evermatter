"""A save that declares new fields ends as its row's save ends.

Defect: the fields commit before the row, and that commit alone settled the save. A row that its save refused was
reported as saved, directly as an uncertain commit and through the busy intake as applied, and its input was dropped.
Defect: a row that only its own commit refused, such as one whose key names another row, left its field declared.
"""

from __future__ import annotations

import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
import test_collection_store_service
from test_collection_store_service import (
    CID,
    KEY,
    LATER,
    OTHER,
    ROW,
    _store_thread_held_with_intake_on,
    _until,
    call,
)
from test_collection_store_summary import sqlite_text
from test_media_store import selected_store as selected_store
from test_snapshot_checks import _busy_save, _queued, _row, _save_in_flight

from evermatter import memory_refs, provenance, record_memory, row_refusal, write_intake
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import preview, record_inputs, runtime
from evermatter.collection_store.writer import CollectionWriter

service = test_collection_store_service.service
original_service = test_collection_store_service.original_service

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
# The busy check reads no more than the row's preparation, so it refuses these at once.
REFUSED_AT_ONCE = tuple(CASES)

# A body that cites an original which the vault does not hold: the save reads it only after the row's own checks.
LOST_ORIGINAL = provenance.encode_origin({"inputs": {"original": {
    "representation": "original", "reference": memory_refs.memory_ref(OTHER), "version": "0" * 64, "size": 1}},
    "assessments": [], "bindings": []})

# The refusals that only the row's own commit gives, whatever its values: the check before the fields passes them.
CASES |= {
    "add, item key of another row": (
        {"action": "append", "item_key": ROW, "item": {"title": "Later", "colour": "red"}},
        {"action": "append", "item_key": ROW, "item": {"title": "Later"}},
        "RECORD_ID_CONFLICT",
    ),
    # `title` is the collection's natural key, so the title alone names the row that `_calls` adds first.
    "add, id column value of another row": (
        {"action": "append", "item": {"title": "Second", "count": 5, "colour": "red"}},
        {"action": "append", "item": {"title": "Second", "count": 5}},
        "RECORD_ID_CONFLICT",
    ),
    "add, id column value of a row with its own key": (
        {"action": "append", "item": {"title": "Canonical", "colour": "red"}},
        {"action": "append", "item": {"title": "Canonical"}},
        "RECORD_NATURAL_KEY_CONFLICT",
    ),
    "add, stale container": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "colour": "red"},
         "expected_container_hash": "0" * 64},
        {"action": "append", "item_key": LATER, "item": {"title": "Later"}, "expected_container_hash": "0" * 64},
        "STALE_RECORD",
    ),
    "add, delivery refused": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "colour": "red"}, "delivery": {"no": 1}},
        {"action": "append", "item_key": LATER, "item": {"title": "Later"}, "delivery": {"no": 1}},
        "INVALID_DELIVERY",
    ),
    "add, original unavailable": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "colour": "red"}, "body": LOST_ORIGINAL},
        {"action": "append", "item_key": LATER, "item": {"title": "Later"}, "body": LOST_ORIGINAL},
        "ORIGIN_INPUT_UNAVAILABLE",
    ),
}
ONLY_AT_COMMIT = tuple(case for case in CASES if case not in REFUSED_AT_ONCE)


@pytest.fixture(autouse=True)
def _a_slow_machine_still_reads_the_row(monkeypatch) -> None:
    """A stale edit's refusal gives up its read of the row early, which these tests are not about."""
    monkeypatch.setattr(row_refusal, "_READ_SECONDS", 20.0)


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
    elif plain["item"]["title"] == "Second":
        call(root, "record_memory", action="append", collection=CID, item={"title": "Second", "count": 1},
             why="add it first")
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
    message = refusal.message
    if code == "RECORD_ID_CONFLICT":
        # The row does not hold the new field either, so the refusal of the save that sent it names it as well.
        assert ", colour. " in message
        message = message.replace(", colour. ", ". ")
    elif code == "STALE_ITEM":
        assert refusal.details["current_values"]["colour"] is None  # shown as empty: no row holds the new field
    assert message == committed.value.message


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


@pytest.mark.parametrize("case", REFUSED_AT_ONCE)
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


@pytest.mark.parametrize("case", ONLY_AT_COMMIT)
def test_a_busy_save_that_only_its_commit_refuses_fails_at_replay_with_no_field_declared(service, monkeypatch, case):
    """An open save can still change what refuses these rows, so they queue, as the same save without a field does."""
    root = service.root
    adding, plain, code = _calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)

    outcome = _queued_outcome(service, monkeypatch, root, adding)

    assert outcome["state"] == "failed"
    assert outcome["error"]["code"] == code
    assert outcome.get("committed") is not True
    assert outcome["arguments"]["item"] == adding["item"]
    assert _rows(root) == before
    assert _manifest_hash(root) == declared


def test_an_add_of_a_retracted_row_before_its_latest_point_declares_no_field(service):
    """Its refusal names every field that the add would write too early, so the new field is one of them."""
    root = service.root
    call(root, "record_memory", action="append", collection=CID, item={"title": "Second", "count": 1}, why="add it")
    (second,) = [row for row in _rows(root) if row["title"] == "Second"]
    call(root, "record_memory", action="retract", collection=CID, item_id=second["id"], why="retract it")
    before, declared = _rows(root), _manifest_hash(root)

    with pytest.raises(OpError) as refused:
        call(root, "record_memory", action="append", collection=CID, new_fields=["colour"],
             item={"title": "Second", "count": 5, "colour": "red"}, effective_at="2020-01-01", why="add it again")

    assert refused.value.code == "EFFECTIVE_BEFORE_CURRENT"
    assert _rows(root) == before
    assert _manifest_hash(root) == declared


def _events(root) -> list[tuple]:
    """Each committed event of the collection: its operation, its generations and its manifest versions."""
    return runtime._server(root).call(lambda: preview.bound_writer(root).connection.execute(
        "SELECT operation,generation_before,generation_after,manifest_version_before,manifest_version_after,request_id "
        "FROM txns WHERE collection_id=? ORDER BY commit_seq", (CID,)).fetchall())


LANDS = {
    "add": {"action": "append", "item_key": LATER, "item": {"title": "Later", "colour": "red"}},
    "edit": {"action": "update", "changes": {"colour": "red"}},
}


def _landing(root, case: str) -> dict:
    named = {"item_id": _row(root)["id"]} if case == "edit" else {}
    return {**LANDS[case], **named, "collection": CID, "new_fields": ["colour"], "why": "colour it"}


@pytest.mark.parametrize("case", list(LANDS))
def test_a_save_that_adds_a_field_commits_one_event_for_the_field_and_one_for_the_row(service, monkeypatch, case):
    root = service.root
    adding, before = _landing(root, case), _events(root)
    commits = []
    mutation = CollectionWriter._mutation

    @contextmanager
    def counted(writer, **options):
        with mutation(writer, **options) as preparation:
            yield preparation
        if not options.get("reconcile"):  # the store publishes views in turns of its own, beside the save
            commits.append(1)

    monkeypatch.setattr(CollectionWriter, "_mutation", counted)
    receipt = call(root, "record_memory", **adding)
    added = _events(root)[len(before):]

    assert receipt["automatic"] is True and receipt["added_fields"] == {"colour": "string"}
    assert [event[0] for event in added] == ["revise", adding["action"]]
    revise, row = added
    assert revise[2] == row[1] and (revise[3] + 1, revise[4]) == (row[3], row[4])  # The row follows the field.
    assert revise[5] == f"{row[5]}:fields"
    assert len(commits) == 1


@pytest.mark.parametrize("case", list(LANDS))
def test_a_failure_as_the_row_is_recorded_takes_the_field_back_and_the_retry_lands_both(service, monkeypatch, case):
    root = service.root
    adding = _landing(root, case)
    before, declared, events = _rows(root), _manifest_hash(root), _events(root)
    insert = CollectionWriter._insert_txn

    def failing(writer, txn, receipt, **options):
        if txn["operation"] == adding["action"]:
            raise collections.CollectionError("RECORD_PUBLICATION_FAILED", "record publication did not commit")
        return insert(writer, txn, receipt, **options)

    with monkeypatch.context() as broken:
        broken.setattr(CollectionWriter, "_insert_txn", failing)
        with pytest.raises(OpError) as refused:
            call(root, "record_memory", **adding)
    assert refused.value.code == "RECORD_PUBLICATION_FAILED"
    assert (_rows(root), _manifest_hash(root), _events(root)) == (before, declared, events)

    assert call(root, "record_memory", **adding)["added_fields"] == {"colour": "string"}
    assert [row["colour"] for row in _rows(root) if row["colour"]] == ["red"]
    assert len(_events(root)) == len(events) + 2


def test_two_saves_at_once_that_add_different_fields_both_land(service):
    root = service.root
    together = threading.Barrier(2)

    def add(title: str, field: str) -> dict:
        together.wait(30)
        return _busy_save(root, "record_memory", action="append", collection=CID, item={"title": title, field: "x"},
                          new_fields=[field], why="add it")

    with ThreadPoolExecutor(max_workers=2) as pool:
        saves = [pool.submit(add, "One", "colour"), pool.submit(add, "Two", "shape")]
        added = [save.result(timeout=30)["added_fields"] for save in saves]

    assert added == [{"colour": "string"}, {"shape": "string"}]
    rows = call(root, "record_memory", action="query", collection=CID)["rows"]
    assert {row["title"]: (row.get("colour"), row.get("shape")) for row in rows} == {
        "Canonical": (None, None), "One": ("x", None), "Two": (None, "x")}


def test_a_file_collection_keeps_the_field_of_a_row_that_only_its_write_refuses(service):
    """A file collection has no transaction for both, so its field commits first; the save still ends as refused."""
    root = service.root
    save = {"action": "append", "collection": KEY, "item_key": LATER, "why": "add it"}

    with pytest.raises(OpError) as refused:
        _busy_save(root, "record_memory", item={"title": "Later", "colour": "red"}, new_fields=["colour"],
                   expected_container_hash="0" * 64, **save)

    assert refused.value.code == "STALE_RECORD"
    assert refused.value.details.get("committed") is not True
    call(root, "record_memory", action="append", collection=KEY, item={"title": "Next", "colour": "red"}, why="add it")


def test_a_file_collection_declares_no_field_for_an_add_that_differs_from_its_row(service):
    root = service.root
    save = {"action": "append", "collection": KEY, "item_key": LATER, "why": "add it"}
    call(root, "record_memory", item={"title": "Later"}, **save)

    with pytest.raises(OpError) as refused:
        _busy_save(root, "record_memory", item={"title": "Later", "colour": "red"}, new_fields=["colour"], **save)

    assert refused.value.code == "RECORD_ID_CONFLICT" and refused.value.details["differing_fields"] == ["colour"]
    with pytest.raises(OpError) as undeclared:
        call(root, "record_memory", action="append", collection=KEY, item={"title": "Next", "colour": "red"}, why="add it")
    assert "colour" in str(undeclared.value)


def _sourced(original_service) -> tuple:
    """A served root and an add with a new field, whose body cites an original that is fetched off the store thread."""
    started, reference, _path, payload, _page = original_service
    body = provenance.encode_origin({"inputs": {"original": {
        "representation": "original", "reference": reference, "version": hashlib.sha256(payload).hexdigest(),
        "size": len(payload)}}, "assessments": [], "bindings": []})
    return started.root, dict(action="append", collection=CID, item_key=LATER, item={"title": "Later", "colour": "red"},
                              body=body, new_fields=["colour"], why="add it")


def test_an_add_that_cites_an_original_lands_with_its_field(original_service):
    root, adding = _sourced(original_service)

    assert call(root, "record_memory", **adding)["added_fields"] == {"colour": "string"}

    assert [(row["title"], row["colour"]) for row in _rows(root)] == [("Later", "red")]


def test_a_field_added_while_an_original_is_fetched_makes_the_save_retry_and_both_fields_land(
        original_service, monkeypatch):
    root, adding = _sourced(original_service)
    acquire, crossed = record_inputs.acquire, []

    def crossing(*arguments, **options):
        if not crossed:
            crossed.append(True)
            call(root, "record_memory", action="append", collection=CID, item_key=OTHER,
                 item={"title": "Other", "shape": "round"}, new_fields=["shape"], why="add another")
        return acquire(*arguments, **options)

    monkeypatch.setattr(record_inputs, "acquire", crossing)
    with pytest.raises(OpError) as moved:
        call(root, "record_memory", **adding)
    assert moved.value.code == "COLLECTION_STORE_BASIS_MOVED"

    # The retry still adds the field, so the first attempt declared nothing.
    assert call(root, "record_memory", **adding)["added_fields"] == {"colour": "string"}
    assert {row["title"]: row["colour"] for row in _rows(root)} == {"Later": "red", "Other": None}


@pytest.fixture
def unchecked_rows(monkeypatch):
    """Turn off the check before the fields, so that only the row's commit refuses the row."""
    monkeypatch.setattr(record_memory, "_refuse_row_save", lambda *_arguments: None)
    monkeypatch.setattr(record_memory, "_declared_by_call", lambda *_arguments: None)


def test_a_row_that_only_its_commit_refuses_ends_the_save_as_that_refusal_not_as_saved(service, unchecked_rows):
    root = service.root
    adding, _plain, code = _calls(root, "current id, value refused")
    before, declared = _rows(root), _manifest_hash(root)

    with pytest.raises(OpError) as refused:
        _busy_save(root, "record_memory", **adding)

    assert refused.value.code == code
    assert refused.value.details.get("committed") is not True
    held = refused.value.details["held"]["held_id"]  # The row's own commit keeps it as a held candidate.
    # The kept candidate carries the field that was not declared, so its resume names the field again.
    assert refused.value.details["retry_with"] == {
        "held": held, "changes": {"count": "<corrected count>"}, "new_fields": ["colour"]}
    assert _rows(root) == before
    assert _manifest_hash(root) == declared  # The row's commit would have declared the field, and refused both.

    resume = {**refused.value.details["retry_with"], "changes": {"count": 3}}
    landed = call(root, "record_memory", action="update", collection=CID, item_id=adding["item_id"], why="resume it",
                  **resume)
    assert landed["added_fields"] == {"colour": "string"}
    assert [(row["count"], row["colour"]) for row in _rows(root)] == [(3, "red")]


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
    assert _manifest_hash(root) == declared  # The replay's commit refused the row, so no field was declared.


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



# The collection with a field that holds grams, so a save can give it a value in another unit.
WEIGHED = sqlite_text().replace("    count: {type: integer}\n",
                                "    count: {type: integer}\n    weight: {type: number, unit: gram}\n")
weighed = pytest.mark.parametrize("service", [WEIGHED], indirect=True, ids=["weighed"])

# Each case: a save with a measured value, the fields it adds (None: a plain save), and the values its row then holds.
MEASURED = {
    "add, new field takes the unit": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "mass": {"value": 5, "unit": "g"}}},
        ["mass"], {"mass": 5},
    ),
    "edit, new field takes the unit": (
        {"action": "update", "changes": {"mass": {"value": 2, "unit": "kg"}}}, ["mass"], {"mass": 2},
    ),
    "add, declared field converted": (
        {"action": "append", "item_key": LATER,
         "item": {"title": "Later", "weight": {"value": 1.5, "unit": "kg"}, "colour": "red"}},
        ["colour"], {"weight": 1500, "colour": "red"},
    ),
    "edit, declared field converted": (
        {"action": "update", "changes": {"weight": {"value": 1.5, "unit": "kg"}, "colour": "red"}},
        ["colour"], {"weight": 1500, "colour": "red"},
    ),
    "plain add, declared field converted": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "weight": {"value": 1.5, "unit": "kg"}}},
        None, {"weight": 1500},
    ),
    "plain edit, declared field converted": (
        {"action": "update", "changes": {"weight": {"value": 1.5, "unit": "kg"}}}, None, {"weight": 1500},
    ),
}

# Each case: a save whose measured value the row's call cannot convert, beside a new field, and the same save without it.
UNCONVERTED = {
    "add": (
        {"action": "append", "item_key": LATER,
         "item": {"title": "Later", "weight": {"value": 3, "unit": "s"}, "colour": "red"}},
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "weight": {"value": 3, "unit": "s"}}},
    ),
    "edit": (
        {"action": "update", "changes": {"weight": {"value": 3, "unit": "s"}, "colour": "red"}},
        {"action": "update", "changes": {"weight": {"value": 3, "unit": "s"}}},
    ),
}


def _measured_call(root, case: str) -> tuple[dict, dict]:
    adding, names, stored = MEASURED[case]
    common = {"collection": CID, "why": "weigh it", **({"new_fields": names} if names else {})}
    if adding["action"] == "update":
        common["item_id"] = _row(root)["id"]
    return {**common, **adding}, stored


def _unconverted_calls(root, case: str) -> tuple[dict, dict]:
    adding, plain = UNCONVERTED[case]
    common = {"collection": CID, "why": "weigh it"}
    if adding["action"] == "update":
        common["item_id"] = _row(root)["id"]
    return {**common, **adding, "new_fields": ["colour"]}, {**common, **plain}


def _saved(root, adding: dict, names) -> dict:
    """The values that the row which `adding` writes holds in the fields `names`."""
    title = "Later" if adding["action"] == "append" else "Canonical"
    (row,) = [row for row in call(root, "record_memory", action="query", collection=CID)["rows"]
              if row["title"] == title]
    return {name: row.get(name) for name in names}


def _queued_outcome(service, monkeypatch, root, adding: dict) -> dict:
    """Send `adding` while the store is busy, and read its queued save once the replay ends it."""
    try:
        with _store_thread_held_with_intake_on(service, monkeypatch), _save_in_flight(
                "record_memory", action="append", collection=CID, item={"title": "Another row"},
                item_key=OTHER, why="record another row"):
            receipt = _busy_save(root, "record_memory", **adding)
        assert receipt["state"] == "queued", receipt
        ref = receipt["queued_write"]["ref"]
        _until(lambda: write_intake.read(root, ref=ref)["queued_write"]["state"] in ("applied", "failed"))
        return write_intake.read(root, ref=ref)["queued_write"]
    finally:
        write_intake.stop(root)


@weighed
@pytest.mark.parametrize("case", list(MEASURED))
def test_a_measured_value_is_saved_as_the_row_converts_it(service, case):
    """Defect: the check before the fields judged `{value, unit}` as sent, while the row's call converts it first, so
    a save that its row accepts was refused SCHEMA_FIELD_TYPE."""
    root = service.root
    adding, stored = _measured_call(root, case)
    write_intake.start(root)
    try:
        receipt = _busy_save(root, "record_memory", **adding)
    finally:
        write_intake.stop(root)

    assert set(receipt.get("added_fields", ())) == set(adding.get("new_fields", ()))
    assert _saved(root, adding, stored) == stored


@weighed
@pytest.mark.parametrize("case", list(MEASURED))
def test_a_busy_measured_value_queues_and_is_saved_as_the_row_converts_it(service, monkeypatch, case):
    """Defect: the busy check judged `{value, unit}` as sent, so it refused a measured value that the commit stores,
    with or without new fields."""
    root = service.root
    adding, stored = _measured_call(root, case)

    outcome = _queued_outcome(service, monkeypatch, root, adding)

    assert outcome["state"] == "applied", outcome
    assert _saved(root, adding, stored) == stored


@weighed
@pytest.mark.parametrize("case", list(UNCONVERTED))
def test_a_measured_value_that_cannot_be_converted_is_refused_before_the_field_is_declared(service, case):
    root = service.root
    adding, plain = _unconverted_calls(root, case)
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
    _assert_refused_as_the_commit_refuses(root, refused.value, plain, "UNIT_QUANTITY_MISMATCH")


@weighed
@pytest.mark.parametrize("case", list(UNCONVERTED))
def test_a_busy_measured_value_that_cannot_be_converted_fails_at_replay_with_no_field_declared(
        service, monkeypatch, case):
    root = service.root
    adding, _plain = _unconverted_calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)

    outcome = _queued_outcome(service, monkeypatch, root, adding)

    assert outcome["state"] == "failed"
    assert outcome["error"]["code"] == "UNIT_QUANTITY_MISMATCH"
    assert outcome.get("committed") is not True
    assert outcome["arguments"]["new_fields"] == ["colour"]
    assert _rows(root) == before
    assert _manifest_hash(root) == declared


# Each case: the refused save that holds a candidate, and the resume of it that adds `colour` (the held id is filled in).
HELD = {
    "add": (
        {"action": "append", "item_key": LATER, "item": {"title": "Later", "count": "x"}},
        {"action": "append", "item_key": LATER, "item": {"colour": "red"}},
        {"action": "append", "item_key": LATER, "item": {"count": 3, "colour": "red"}},
    ),
    "edit": (
        {"action": "update", "changes": {"title": 7.5}},
        {"action": "update", "changes": {"colour": "red"}},
        {"action": "update", "changes": {"title": "Fixed", "colour": "red"}},
    ),
}


def _held_calls(root, case: str) -> tuple[OpError, dict, dict]:
    """The refusal that holds the candidate, a resume of it that still carries its refused value, and one that fixes it."""
    first, refused, fixed = HELD[case]
    common = {"collection": CID, "why": "resume it"}
    if first["action"] == "update":
        common["item_id"] = _row(root)["id"]
    with pytest.raises(OpError) as holding:
        call(root, "record_memory", **common, **first)
    resume = {**common, "held": holding.value.details["held"]["held_id"], "new_fields": ["colour"]}
    return holding.value, {**resume, **refused}, {**resume, **fixed}


@pytest.mark.parametrize("case", list(HELD))
def test_a_resumed_held_candidate_its_save_refuses_declares_no_field(service, case):
    """Defect: a resume runs beside the store thread, where the check before the fields read nothing, so a resume
    that its save refused declared its fields first."""
    root = service.root
    holding, resume, _fixed = _held_calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)

    with pytest.raises(OpError) as refused:
        call(root, "record_memory", **resume)

    assert (refused.value.code, refused.value.message) == (holding.code, holding.message)
    assert refused.value.details.get("committed") is not True
    assert _rows(root) == before
    assert _manifest_hash(root) == declared


@pytest.mark.parametrize("case", list(HELD))
def test_a_resumed_held_candidate_that_its_save_accepts_adds_its_field(service, case):
    root = service.root
    _holding, _resume, fixed = _held_calls(root, case)

    receipt = call(root, "record_memory", **fixed)

    assert receipt["added_fields"] == {"colour": "string"}
    title = "Later" if fixed["action"] == "append" else "Fixed"
    (row,) = [row for row in _rows(root) if row["title"] == title]
    assert row["colour"] == "red"


@pytest.mark.parametrize("case", list(HELD))
def test_a_busy_resumed_held_candidate_its_save_refuses_fails_at_replay_with_no_field_declared(service, monkeypatch, case):
    """The busy check leaves a resume to its replay, which checks the row with the held candidate merged before it
    declares the field."""
    root = service.root
    holding, resume, _fixed = _held_calls(root, case)
    before, declared = _rows(root), _manifest_hash(root)

    outcome = _queued_outcome(service, monkeypatch, root, resume)

    assert outcome["state"] == "failed"
    assert outcome["error"]["code"] == holding.code
    assert outcome.get("committed") is not True
    assert outcome["arguments"]["new_fields"] == ["colour"]
    assert _rows(root) == before
    assert _manifest_hash(root) == declared
