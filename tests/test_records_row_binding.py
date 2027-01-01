"""Finding and editing a Records row by its id on a store collection (OpenSpec harden-records-import-and-row-access)."""

from __future__ import annotations

import json

import pytest
from test_collection_store_importer import CID as WORKOUTS
from test_collection_store_importer import ndjson, run, setup, start
from test_collection_store_writer import CID, KEY, OTHER, create
from test_collection_store_writer import store as store
from test_governance_egress import write_scope

from evermatter import page_ids, query_data, record_governance
from evermatter.cli_ops import OpError
from evermatter.collection_store import typed_storage
from evermatter.collection_store.preview import bind_row, preview_store
from evermatter.governance import policy
from evermatter.governance.principal import (
    ClientBinding,
    OriginSessionBinding,
    RequestPrincipal,
    owner_principal,
    request_scope,
)
from evermatter.record_memory import record_memory

ROWS = 1_100
MAPPING = {
    "fields": {"exercise_id": "id", "kind": "kind"},
    "on_invalid": "skip",
    "coverage": {name: {"classification": None} for name in ("id", "kind")},
}


def test_edit_by_row_id_binds_one_row_of_a_large_collection_without_paging_it(store, monkeypatch):
    """Finding a row by paging the collection costs the whole collection and fails at the response cap."""
    setup(store, ndjson({"id": f"r{index:04}", "kind": "run"} for index in range(ROWS)))
    start(store, mapping=MAPPING)
    run(store)
    paged = []
    query = record_governance.query_collection
    monkeypatch.setattr(record_governance, "query_collection", lambda *a, **k: paged.append(1) or query(*a, **k))
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        found = record_memory(
            store.root, "query", collection=WORKOUTS, columns=["exercise_id"], limit=1,
            filters=[{"column": "exercise_id", "op": "eq", "value": "r0777"}],
        )
        row_id, paged[:] = found["rows"][0]["id"], []

        record_memory(store.root, "update", collection=WORKOUTS, item_id=row_id,
                      changes={"kind": "tempo"}, why="correct the kind")
        assert paged == []
        with pytest.raises(OpError) as stale:
            record_memory(store.root, "update", collection=WORKOUTS, item_id=row_id,
                          changes={"kind": "long"}, why="stale id")

    stored = {values["exercise_id"]: values["kind"] for _, values in typed_storage.collection_values(store.connection, WORKOUTS)}
    assert len(stored) == ROWS and stored["r0777"] == "tempo" and stored["r0776"] == "run"
    assert stale.value.code == "STALE_ITEM"
    assert page_ids.is_page_id(stale.value.details["current_id"]) and stale.value.details["current_id"] != row_id


def test_a_query_page_that_fits_as_rows_but_not_as_rendered_shrinks_and_continues(store):
    """The cap counts the rendered page, with its envelope and source list: rows alone under it still overflowed it."""
    setup(store, ndjson({"id": f"r{index:04}", "kind": "run"} for index in range(ROWS)))
    start(store, mapping=MAPPING)
    run(store)
    seen, pages, token = [], 0, None
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        while True:
            page = record_memory(store.root, "query", collection=WORKOUTS, columns=["exercise_id", "item_version"],
                                 limit=query_data.HARD_ROW_CAP, continuation=token)
            assert len(page["rendered"].encode()) <= query_data.MAX_RESPONSE_BYTES
            seen += [row["exercise_id"] for row in page["rows"]]
            pages, token = pages + 1, page["continuation"]
            if token is None:
                break
    assert pages > 1
    assert sorted(seen) == [f"r{index:04}" for index in range(ROWS)]


def test_a_withheld_row_id_is_refused_like_an_absent_one(store, tmp_path, monkeypatch):
    """A stale or current id of a row the caller cannot read must not tell it from a row that never existed."""
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    hidden = store.append_record(CID, item={"title": "Protected"}, item_key=OTHER, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        ids = {row["title"]: row["id"] for row in record_memory(store.root, "query", collection=CID)["rows"]}
        store.update_record(CID, item_key=OTHER, changes={"title": "Protected again"},
                            expected_container_hash=hidden["after_container_hash"],
                            expected_item_version=hidden["after_item_hash"], why="correct")
    write_scope(store.root, paths=f"Records/**/{OTHER}.md")
    scope_id = next(iter(policy.load(store.root).scopes))
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({"version": 1, "default_denied_scope_ids": [scope_id], "clients": [{
        "issuer": "urn:fixture:issuer", "client_id": "configured-client", "denied_scope_ids": [scope_id]}]}))
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    limited_owner = RequestPrincipal(
        "owner", surface="mcp", issuer_family="mcp-oauth:fixture", remote_owner=True,
        client_binding=ClientBinding("urn:fixture:issuer", "configured-client"),
        origin_session=OriginSessionBinding("fixture-session", "fixture-generation", "fixture-audience"))
    absent = page_ids.part_id("44444444-4444-4444-8444-444444444444", "x")

    def refusal(item_id):
        with request_scope(limited_owner), preview_store(store.root, store.handle), pytest.raises(OpError) as error:
            record_memory(store.root, "update", collection=CID, item_id=item_id, changes={"title": "x"}, why="try")
        return error.value.code, error.value.details, str(error.value).replace(item_id, "<id>")

    # The hidden row's old id is stale, and a stale id answers with the row's current id: only for a readable row.
    assert refusal(ids["Protected"]) == refusal(absent) == ("ITEM_NOT_FOUND", {}, refusal(absent)[2])
    with request_scope(limited_owner), preview_store(store.root, store.handle):
        query = record_memory(store.root, "query", collection=CID, columns=["title", "item_version"])
        bound = bind_row(store.root, CID, ids["Allowed"])
    assert [row["title"] for row in query["rows"]] == ["Allowed"]
    assert bound == {"item_key": KEY, "expected_item_version": query["rows"][0]["item_version"],
                     "expected_container_hash": query["snapshot"]}


def test_a_record_id_finds_only_a_row_that_the_caller_may_read(store, tmp_path, monkeypatch):
    """`record_id` names a row: a key of a hidden row answers as a key that no row has."""
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    store.append_record(CID, item={"title": "Protected"}, item_key=OTHER, why="capture")
    write_scope(store.root, paths=f"Records/**/{OTHER}.md")
    scope_id = next(iter(policy.load(store.root).scopes))
    config = tmp_path / "host-boundary.json"
    config.write_text(json.dumps({"version": 1, "default_denied_scope_ids": [scope_id], "clients": [{
        "issuer": "urn:fixture:issuer", "client_id": "configured-client", "denied_scope_ids": [scope_id]}]}))
    monkeypatch.setenv("EVERMATTER_CONNECTOR_BOUNDARY_CONFIG", str(config))
    limited_owner = RequestPrincipal(
        "owner", surface="mcp", issuer_family="mcp-oauth:fixture", remote_owner=True,
        client_binding=ClientBinding("urn:fixture:issuer", "configured-client"),
        origin_session=OriginSessionBinding("fixture-session", "fixture-generation", "fixture-audience"))
    nobody = "44444444-4444-4444-8444-444444444444"

    def refusal(record_id):
        with request_scope(limited_owner), preview_store(store.root, store.handle), pytest.raises(OpError) as error:
            record_memory(store.root, "update", collection=CID, item_id=record_id, changes={"title": "x"}, why="try")
        return error.value.code, error.value.details, str(error.value).replace(record_id, "<id>")

    assert refusal(KEY)[0] == "COLLECTION_CONNECTOR_LIMITED", "the row is found, and this connection edits no rows"
    assert refusal(OTHER) == refusal(nobody)
    assert refusal(OTHER)[0] == "ITEM_NOT_FOUND"


def _edit(store, item_id: str, title: str) -> None:
    record_memory(store.root, "update", collection=CID, item_id=item_id, changes={"title": title},
                  why="rename")


def test_a_row_named_as_json_text_of_its_key_and_version_is_edited_under_the_stale_check(store):
    """Defect (2026-11-30): an edit whose row came as the JSON text of the query row's key and
    version failed with ITEM_NOT_FOUND, though it names one version of one row."""
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        query = record_memory(store.root, "query", collection=CID,
                              columns=["title", "item_version"])
        (row,) = query["rows"]
        text = json.dumps({"record_id": KEY, "item_version": row["item_version"]})

        _edit(store, text, "Renamed")
        with pytest.raises(OpError) as stale:
            _edit(store, text, "Renamed again")
        (after,) = record_memory(store.root, "query", collection=CID, columns=["title"])["rows"]

    assert after["title"] == "Renamed"
    assert stale.value.code == "STALE_ITEM"


@pytest.mark.parametrize("named", [KEY, json.dumps({"record_id": KEY})], ids=["key", "json"])
def test_an_edit_by_key_applies_until_a_change_wrote_the_same_field(store, named):
    """Defect (2027-01-01): an edit that named its row by key was refused also where no change could be lost. A key
    stands for the version that added the row, so a field that moved since then still refuses."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        first = _update(store, named, changes={"count": 2})
        second = _update(store, named, changes={"title": "Renamed"})
        for arguments in ({"changes": {"count": 3}}, {"delete_fields": ["count"]}):
            with pytest.raises(OpError) as refused:
                _update(store, named, **arguments)
            assert refused.value.code == "ITEM_ID_IS_KEY" and "count" in refused.value.details["moved_fields"]
        after, current = _seen(store)

    assert (after["title"], after["count"]) == ("Renamed", 2)
    assert "applied_to_current" not in first, "the row still had the version that added it"
    assert second["applied_to_current"]["applied_id"] == page_ids.part_id(KEY, first["after_item_hash"])
    assert refused.value.details["current_id"] == current and current in refused.value.message


def test_a_retract_by_key_is_still_refused(store):
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        with pytest.raises(OpError) as refused:
            record_memory(store.root, "retract", collection=CID, item_id=KEY, why="a mistake")
    assert refused.value.code == "ITEM_ID_IS_KEY"


def test_json_text_with_another_key_is_refused_with_the_form_that_names_a_row(store):
    create(store)
    store.append_record(CID, item={"title": "Allowed"}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        with pytest.raises(OpError) as refused:
            _edit(store, json.dumps({"id": KEY, "item_version": "v1"}), "Renamed")
    assert refused.value.code == "INVALID_ARGUMENT"
    assert "Name the row by its `id`" in refused.value.message


def test_an_edit_by_a_stale_id_applies_when_only_other_fields_moved_and_history_keeps_both_versions(store):
    """Defect: an edit by an id that a later change to other fields made stale was refused, though it meant the same
    on the current version, and the save was lost. It now applies to the current version; the receipt and history keep
    the version the caller named beside the one it was applied to. A change to the same field still refuses."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        (row,) = record_memory(store.root, "query", collection=CID, columns=["title", "item_version"])["rows"]
        named = page_ids.part_id(KEY, row["item_version"])
        moved = record_memory(store.root, "update", collection=CID, item_id=named, changes={"count": 2},
                              why="recount")

        applied = record_memory(store.root, "update", collection=CID, item_id=named,
                                changes={"title": "Renamed"}, why="rename")
        with pytest.raises(OpError) as conflicting:
            record_memory(store.root, "update", collection=CID, item_id=named, changes={"count": 3}, why="recount")
        (after,) = record_memory(store.root, "query", collection=CID, columns=["title", "count"])["rows"]
        latest = record_memory(store.root, "history", collection=CID, item_key=KEY)["revisions"][0]

    assert (after["title"], after["count"]) == ("Renamed", 2)
    assert applied["applied_to_current"]["named_id"] == named
    assert applied["applied_to_current"]["applied_id"] == page_ids.part_id(KEY, moved["after_item_hash"])
    assert page_ids.part_id(KEY, applied["named_item_hash"]) == named
    assert applied["before_item_hash"] == moved["after_item_hash"]
    assert (latest["named_item_hash"], latest["before_item_hash"]) == (
        applied["named_item_hash"], moved["after_item_hash"])
    assert conflicting.value.code == "STALE_ITEM"


def _seen(store) -> tuple[dict, str]:
    """The row and the id that a caller holds after it read the row."""
    (row,) = record_memory(store.root, "query", collection=CID, columns=["title", "count", "item_version"])["rows"]
    return row, page_ids.part_id(KEY, row["item_version"])


def _update(store, item_id: str, why: str = "edit", **arguments) -> dict:
    return record_memory(store.root, "update", collection=CID, item_id=item_id, why=why, **arguments)


def test_a_held_edit_resumed_by_a_stale_id_is_refused_when_a_field_it_holds_moved(store):
    """Defect: the check read only the changes that the call supplied, so a resumed candidate overwrote a value that
    another session wrote after the id was read. The merged edit decides, and the refusal names what moved."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        with pytest.raises(OpError) as invalid:
            _update(store, named, changes={"count": 5, "title": 7.5})
        held = invalid.value.details["held"]["held_id"]
        _update(store, named, changes={"count": 7})
        _, current = _seen(store)

        with pytest.raises(OpError) as stale:
            _update(store, named, changes={"title": "Renamed"}, held=held)
        after, _ = _seen(store)

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
    assert stale.value.details["current_id"] == current
    assert "count" in stale.value.message and current in stale.value.message
    assert (after["title"], after["count"]) == ("Allowed", 7)


def test_an_edit_by_a_stale_id_that_removes_a_field_is_refused_only_when_that_field_moved(store):
    """A removed field is a written field: its removal must not take a value that another session wrote since."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, first = _seen(store)
        _update(store, first, changes={"count": 7})
        with pytest.raises(OpError) as stale:
            _update(store, first, delete_fields=["count"])
        kept, second = _seen(store)
        _update(store, second, changes={"title": "Renamed"})
        applied = _update(store, second, delete_fields=["count"])
        after, _ = _seen(store)

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
    assert kept["count"] == 7
    assert applied["applied_to_current"]["named_id"] == second
    assert (after["title"], after.get("count")) == ("Renamed", None)


def test_an_edit_by_a_stale_id_is_refused_when_a_later_change_removed_the_field(store):
    """A field that a later version removed moved, though that version holds no value of it."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        _update(store, named, delete_fields=["count"])
        for arguments in ({"changes": {"count": 3}}, {"changes": {"title": "Renamed"}, "delete_fields": ["count"]}):
            with pytest.raises(OpError) as stale:
                _update(store, named, **arguments)
            assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
        after, _ = _seen(store)

    assert (after["title"], after.get("count")) == ("Allowed", None)


def test_a_held_removal_resumed_by_a_stale_id_is_refused_when_the_field_moved(store):
    """The held candidate's removals are part of the merged edit, as its changes are."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        with pytest.raises(OpError) as invalid:
            _update(store, named, changes={"title": 7.5}, delete_fields=["count"])
        held = invalid.value.details["held"]["held_id"]
        _update(store, named, changes={"count": 7})
        with pytest.raises(OpError) as stale:
            _update(store, named, changes={"title": "Renamed"}, held=held)
        after, _ = _seen(store)

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
    assert (after["title"], after["count"]) == ("Allowed", 7)


def test_a_past_dated_edit_by_a_stale_id_is_refused_when_a_later_change_wrote_the_field_at_a_past_time(store):
    """Defect: the check compared current values only, so a past value that another session recorded after the id was
    read was overwritten in the row's timeline, and a resend of the same edit was recorded twice."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture",
                        effective_at="2026-03-01")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        _update(store, named, changes={"count": 4}, effective_at="2026-01-01")
        with pytest.raises(OpError) as stale:
            _update(store, named, changes={"count": 3}, effective_at="2026-01-01")
        spans = record_memory(store.root, "query", collection=CID,
                              timeline={"field": "count", "from": "2020-01-01", "to": "2026-12-31"})["spans"]
        applied = _update(store, named, changes={"title": "Earlier title"}, effective_at="2026-01-01")

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
    assert [(span["value"], span["effective_from"]) for span in spans] == [(4, "2026-01-01"), (1, "2026-03-01")]
    assert applied["applied_to_current"]["named_id"] == named


def test_a_correction_by_a_stale_id_is_refused_when_the_write_it_corrects_was_corrected_since(store):
    """A correction that names no field writes the fields of the write it corrects, so those decide."""
    create(store)
    first = store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture",
                                effective_at="2026-03-01")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        point = _update(store, named, changes={"count": 4}, effective_at="2026-04-01")["audit_correlation"]
        _, seen = _seen(store)
        _update(store, seen, changes={"title": "Renamed"}, why="another field")
        applied = _update(store, seen, corrects=point, effective_at="2026-04-02")
        with pytest.raises(OpError) as stale:
            _update(store, seen, corrects=point, effective_at="2026-04-03")

    assert first["audit_correlation"] != point
    assert applied["applied_to_current"]["named_id"] == seen
    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])


def test_an_edit_by_a_stale_id_is_refused_when_the_body_it_writes_moved(store):
    """No Records call sends a body, but a held candidate can carry one, so the writer decides it with the fields."""
    from evermatter.collection_store import record_inputs
    from evermatter.structured_collections import CollectionError

    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture", body="First.")

    def edit(item_id, **arguments):
        container, version = store.current_guards(CID, KEY)
        with record_inputs.named_row(KEY, item_id):
            return store.update_record(CID, item_key=KEY, expected_container_hash=container,
                                       expected_item_version=version, why="edit", **arguments)

    with request_scope(owner_principal()):
        with preview_store(store.root, store.handle):
            _, named = _seen(store)
        edit(named, changes={}, body="Second.")
        with pytest.raises(CollectionError) as stale:
            edit(named, changes={}, body="Third.")
        applied = edit(named, changes={"title": "Renamed"})

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["body"])
    assert page_ids.part_id(KEY, applied["named_item_hash"]) == named


@pytest.mark.parametrize("field", ["title", "colour"])
def test_a_stale_edit_with_new_fields_keeps_the_version_its_caller_named(store, field):
    """Defect: with `new_fields` the write ran as a second call that no longer knew the id, so neither the reply nor
    the history said that the edit named an older version."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        moved = _update(store, named, changes={"count": 7})
        applied = _update(store, named, changes={field: "Red"}, new_fields=[field])
        latest = record_memory(store.root, "history", collection=CID, item_key=KEY)["revisions"][0]

    assert applied["applied_to_current"]["named_id"] == named
    assert page_ids.part_id(KEY, applied["named_item_hash"]) == named
    assert (latest["named_item_hash"], latest["before_item_hash"]) == (
        applied["named_item_hash"], moved["after_item_hash"])


def test_a_stale_edit_that_new_fields_carries_is_refused_before_it_declares_a_field(store):
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        _, named = _seen(store)
        _update(store, named, changes={"count": 7})
        with pytest.raises(OpError) as stale:
            _update(store, named, changes={"count": 3, "colour": "Red"}, new_fields=["colour"])
        manifest = record_memory(store.root, "inspect", collection=CID)

    assert (stale.value.code, stale.value.details["moved_fields"]) == ("STALE_ITEM", ["count"])
    assert "colour" not in json.dumps(manifest, default=str)


def test_a_stale_id_that_two_kept_versions_share_proves_nothing(store, monkeypatch):
    """Defect: a row id keeps 20 bits of a version, and the first version with those bits was taken as the named one."""
    create(store)
    store.append_record(CID, item={"title": "Allowed", "count": 1}, item_key=KEY, why="capture")
    with request_scope(owner_principal()), preview_store(store.root, store.handle):
        first, named = _seen(store)
        second = _update(store, named, changes={"count": 2})["after_item_hash"]
        _, current = _seen(store)
        _update(store, current, changes={"count": 3})
        whole = page_ids.part_id
        monkeypatch.setattr(page_ids, "part_id", lambda key, version: whole(
            key, first["item_version"] if version == second else version))
        with pytest.raises(OpError) as stale:
            _update(store, named, changes={"title": "Renamed"})
        after, _ = _seen(store)

    assert stale.value.code == "STALE_ITEM" and "moved_fields" not in stale.value.details
    assert after["title"] == "Allowed"
