"""A unique reference holds each value once, and a protected row is not retracted from under its referrers.

The fixtures invent Records collections: sites (natural key `code`), and diaries whose `site` field
refers to them.
"""

import uuid

import pytest
from test_collection_row_reference_joins import built, warming
from test_collection_row_references import (
    DIARY,
    SITES,
    collection_text,
    create,
    diary_text,
    revise,
    sites_text,
)
from test_collection_store_governance import _record_writer
from test_collection_store_writer import store as store
from test_governance_egress import write_rule, write_scope
from test_records_bulk_upsert import EVIDENCE, _evidence

from evermatter import commands
from evermatter.cli_ops import OpError
from evermatter.collection_store.preview import preview_store
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.writer_lease import invoke_command

LOG = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
NORTH = "00000000-0000-4000-8000-0000000000a1"
YARD = "00000000-0000-4000-8000-0000000000a2"
ENTRIES = [str(uuid.UUID(int=0x40008000_00000000_0000 + n)) for n in range(1, 8)]


def reference(extra="", field="site"):
    return f"    {field}: {{type: string, references: {{collection: {SITES}{extra}}}}}\n"


UNIQUE = reference(", unique: true")
PROTECTED = reference(", on_retract: refuse")


def call(store, who=None, **arguments):
    command = next(command for command in commands.COMMANDS if command.name == "record_memory")
    with request_scope(who or owner_principal()), preview_store(store.root, store.handle):
        return invoke_command(command, store.root, **arguments)


def refused(store, who=None, **arguments):
    with pytest.raises(OpError) as error:
        call(store, who, **arguments)
    return error.value.as_public_dict()


def append(store, key, item, collection=DIARY, who=None):
    return call(store, who, action="append", collection=collection, item=item, item_key=key, why="record")


def refused_append(store, key, item, collection=DIARY, who=None):
    return refused(store, who, action="append", collection=collection, item=item, item_key=key, why="record")


def guards(store, collection, key):
    with request_scope(owner_principal()):
        container, version = store.current_guards(collection, key)
    return {"expected_container_hash": container, "expected_item_version": version}


def update(store, key, changes, collection=DIARY, who=None):
    return call(store, who, action="update", collection=collection, item_key=key, changes=changes,
                why="correct", **guards(store, collection, key))


def refused_update(store, key, changes, collection=DIARY, who=None):
    return refused(store, who, action="update", collection=collection, item_key=key, changes=changes,
                   why="correct", **guards(store, collection, key))


def retract(store, key, collection=SITES, who=None):
    return call(store, who, action="retract", collection=collection, item_key=key, why="entered in error",
                **guards(store, collection, key))


def refused_retract(store, key, collection=SITES, who=None):
    return refused(store, who, action="retract", collection=collection, item_key=key, why="entered in error",
                   **guards(store, collection, key))


def bulk(store, rows, collection=DIARY, **arguments):
    with request_scope(owner_principal()):
        container, _ = store.current_guards(collection)
    return call(store, action="bulk_upsert", collection=collection, rows=[{"item": row} for row in rows],
                why="import", source=EVIDENCE, expected_container_hash=container, **arguments)


def sites(store):
    create(store, SITES, sites_text(), "Sites")
    for key, code in ((NORTH, "north"), (YARD, "yard")):
        store.append_record(SITES, item={"code": code}, item_key=key, why="record")


def diary(store, fields, cid=DIARY, name="Diary"):
    create(store, cid, diary_text(fields, cid=cid), name)


def stored(store, collection=DIARY):
    return sorted(row.get("site") or "" for row in
                  call(store, action="query", collection=collection,
                       query={"version": 1, "select": ["site"]})["rows"])


# --- unique: covered writes ----------------------------------------------------------------------


def test_a_second_row_holding_a_unique_value_is_refused_naming_the_row(store):
    """Without the check one parent silently gains two children, the case a unique reference exists to stop."""
    sites(store)
    diary(store, UNIQUE)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    error = refused_append(store, ENTRIES[1], {"title": "b", "site": "north"})
    assert error["code"] == "RECORD_UNIQUE_CONFLICT"
    assert error["details"]["field"] == "site"
    assert error["details"]["item_keys"] == [ENTRIES[0]]
    assert "north" in error["message"] and ENTRIES[0] in error["message"]
    assert stored(store) == ["north"]


def test_rows_with_no_value_are_exempt(store):
    """A row whose parent is not known yet must not collide with every other such row."""
    sites(store)
    diary(store, UNIQUE)
    for key, item in zip(ENTRIES, ({"title": "a"}, {"title": "b"}, {"title": "c", "site": ""},
                                   {"title": "d", "site": ""}, {"title": "e", "site": None}), strict=False):
        append(store, key, item)
    assert len(stored(store)) == 5


def test_two_spellings_of_one_row_ref_are_one_value(store):
    """The two URI schemes name one row, so comparing raw text would let a second child in."""
    sites(store)
    diary(store, UNIQUE)
    append(store, ENTRIES[0], {"title": "a", "site": f"evermatter://record/{SITES}/{NORTH}"})
    error = refused_append(store, ENTRIES[1], {"title": "b", "site": f"exomem://record/{SITES}/{NORTH}"})
    assert error["code"] == "RECORD_UNIQUE_CONFLICT" and error["details"]["item_keys"] == [ENTRIES[0]]


def test_an_update_and_a_revival_check_the_value_too(store):
    """A check on append alone would let either of the other write paths store the duplicate."""
    sites(store)
    diary(store, UNIQUE)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    append(store, ENTRIES[1], {"title": "b", "site": "yard"})
    assert refused_update(store, ENTRIES[1], {"site": "north"})["code"] == "RECORD_UNIQUE_CONFLICT"
    update(store, ENTRIES[1], {"title": "b again"})  # its own value is not a conflict
    retract(store, ENTRIES[0], collection=DIARY)
    update(store, ENTRIES[1], {"site": "north"})
    assert refused_append(store, ENTRIES[0], {"title": "a", "site": "north"})["code"] == "RECORD_UNIQUE_CONFLICT"
    assert stored(store) == ["north"]


@pytest.mark.parametrize("on_reject", ["abort", "skip"])
def test_a_bulk_upsert_that_repeats_a_value_is_refused_naming_the_row(store, on_reject):
    """A batch must be refused row by row, never as a database integrity error that names nothing."""
    sites(store)
    diary(store, UNIQUE)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    _evidence(store.root)
    result = bulk(store, [{"title": "b", "site": "north"}, {"title": "c", "site": "yard"},
                          {"title": "d", "site": "yard"}, {"title": "e"}], on_reject=on_reject)
    rejected = {row["index"]: row for row in result["rows"] if row["outcome"] == "rejected"}
    assert sorted(rejected) == [0, 2]
    assert rejected[0]["code"] == rejected[2]["code"] == "RECORD_UNIQUE_CONFLICT"
    assert rejected[0]["item_keys"] == [ENTRIES[0]]
    assert rejected[2]["item_keys"] == [result["rows"][1]["item_key"]]
    assert stored(store) == (["north"] if on_reject == "abort" else ["", "north", "yard"])


# --- unique: where it is declared ----------------------------------------------------------------


@pytest.mark.parametrize(("fields", "word"), [
    pytest.param(f"    seen: {{type: array, items: {{type: string}}, "
                 f"references: {{collection: {SITES}, unique: true}}}}\n", "many", id="many"),
    pytest.param("    visits:\n      type: array\n      items:\n        type: object\n        properties:\n"
                 f"          site: {{type: string, references: {{collection: {SITES}, unique: true}}}}\n",
                 "member", id="member"),
    pytest.param("    code: {type: string}\n" + reference(", unique: true, key: {code: code}"),
                 "composite", id="composite"),
])
def test_uniqueness_is_declared_only_on_one_value_of_one_field(store, fields, word):
    """An index over one column cannot hold these, so accepting the declaration would promise nothing."""
    sites(store)
    with request_scope(owner_principal()), pytest.raises(ValueError) as error:
        create(store, DIARY, diary_text(fields), "Diary")
    assert error.value.code == "UNIQUE_REFERENCE_UNAVAILABLE"
    assert word in error.value.reason


def test_uniqueness_needs_a_published_projection(store):
    """A collection with no native projection has no table to hold the index."""
    sites(store)
    text = diary_text(UNIQUE).replace("view_mode: summary\n", "")
    with request_scope(owner_principal()), pytest.raises(ValueError) as error:
        create(store, DIARY, text, "Diary")
    assert error.value.code == "UNIQUE_REFERENCE_UNAVAILABLE" and "projection" in error.value.reason


def test_a_revise_adding_unique_over_repeated_values_is_refused_with_the_count(store):
    """Building the index over duplicates would fail after the declaration was accepted."""
    sites(store)
    diary(store, reference())
    for key, title, value in zip(ENTRIES, "abcde", ("north", "north", "yard", "", ""), strict=False):
        append(store, key, {"title": title, "site": value})
    with request_scope(owner_principal()), pytest.raises(ValueError) as error:
        revise(store, DIARY, diary_text(UNIQUE))
    assert error.value.code == "UNIQUE_REFERENCE_UNAVAILABLE"
    assert error.value.details["repeated_values"] == 1


def test_writes_wait_for_a_new_unique_index_and_are_then_checked(store):
    """Until the index is built nothing enforces the declaration, so a write would pass unchecked."""
    sites(store)
    diary(store, reference())
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    revise(store, DIARY, diary_text(UNIQUE))
    error = refused_append(store, ENTRIES[1], {"title": "b", "site": "yard"})
    assert error["code"] == "UNIQUE_INDEX_BUILDING"
    assert error["details"]["status"] == "retryable" and error["details"]["committed"] is False
    _evidence(store.root)
    with pytest.raises(AssertionError):
        assert bulk(store, [{"title": "c"}])["committed"]
    while not store.backfill_query_indexes(DIARY):
        pass
    assert refused_append(store, ENTRIES[1], {"title": "b", "site": "north"})["code"] == "RECORD_UNIQUE_CONFLICT"
    append(store, ENTRIES[1], {"title": "b", "site": "yard"})


def test_a_writer_who_cannot_read_the_target_learns_nothing_from_a_unique_reference(store, tmp_path, monkeypatch):
    """The check compares values of the declaring collection only, so no outcome can depend on the target."""
    sites(store)
    diary(store, UNIQUE)
    write_scope(store.root, paths="Records/Sites/**")
    write_rule(store.root, ceiling=0)
    writer = _record_writer(store, tmp_path, monkeypatch)
    real, missing = (append(store, key, {"title": value, "site": value}, who=writer)
                     for key, value in zip(ENTRIES, ("north", "nowhere"), strict=False))
    assert set(real) == set(missing)
    errors = [refused_append(store, ENTRIES[2], {"title": "again", "site": value}, who=writer)
              for value in ("north", "nowhere")]
    assert {error["code"] for error in errors} == {"RECORD_UNIQUE_CONFLICT"}
    assert set(errors[0]["details"]) == set(errors[1]["details"])


# --- on_retract ----------------------------------------------------------------------------------


def test_retracting_a_row_that_referrers_name_is_refused_with_their_count(store):
    """Without the refusal the retract leaves references to a row that is no longer there."""
    sites(store)
    diary(store, PROTECTED)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    error = refused_retract(store, NORTH)
    assert error["code"] == "RECORD_REFERENCED"
    assert error["details"]["referrers"] == [{"collection": DIARY, "title": "Diary", "count": 1}]
    assert error["details"]["others"] is False
    assert "Diary" in error["message"]
    retract(store, YARD)  # no row names it
    retract(store, ENTRIES[0], collection=DIARY)
    retract(store, NORTH)


def test_a_rekey_is_refused_only_while_a_referrer_holds_the_old_key(store):
    """A referrer holding the row ref survives a re-key; one holding the key text would be left unresolved."""
    sites(store)
    diary(store, PROTECTED)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    error = refused_update(store, NORTH, {"code": "north-gate"}, collection=SITES)
    assert error["code"] == "RECORD_REFERENCED"
    update(store, NORTH, {"name": "North gate"}, collection=SITES)  # the key is unchanged
    update(store, ENTRIES[0], {"site": f"evermatter://record/{SITES}/{NORTH}"})
    update(store, NORTH, {"code": "north-gate"}, collection=SITES)


def test_protection_needs_write_authority_over_the_target(store, tmp_path, monkeypatch):
    """A writer of one collection must not be able to block retracts in a collection they may only read."""
    sites(store)
    diary(store, reference())
    write_scope(store.root, paths="Records/Elsewhere/**")  # the connector needs its protected scope
    writer = _record_writer(store, tmp_path, monkeypatch)
    scopes = store.root / "Knowledge Base/_Governance/scopes"
    written = scopes / "record-writes.yaml"
    written.write_text(written.read_text().replace("Records/**", "Records/Diary/**"))
    (scopes / "record-reads.yaml").write_text(
        'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FW3\npaths: ["Records/Sites/**"]\n')
    with request_scope(writer):
        revise(store, DIARY, diary_text(reference() + "    note: {type: string}\n"))  # readable and writable
        with pytest.raises(ValueError) as error:
            revise(store, DIARY, diary_text(PROTECTED))
    assert error.value.code == "ON_RETRACT_NEEDS_TARGET_WRITE"
    revise(store, DIARY, diary_text(PROTECTED))  # the owner writes both


def test_a_protected_row_waits_while_the_index_warms(store):
    """A warming index does not know every referrer, so allowing the retract would fail open."""
    sites(store)
    diary(store, PROTECTED)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    warming(store, DIARY)
    for error in (refused_retract(store, NORTH),
                  refused_update(store, NORTH, {"code": "north-gate"}, collection=SITES)):
        assert error["code"] == "REFERENCE_PROTECTION_WARMING"
        assert error["details"]["status"] == "retryable" and error["details"]["committed"] is False
        assert "Diary" not in str(error) and DIARY not in str(error)
    update(store, NORTH, {"name": "North gate"}, collection=SITES)
    built(store, DIARY)
    assert refused_retract(store, NORTH)["code"] == "RECORD_REFERENCED"
    retract(store, YARD)


@pytest.mark.parametrize("hidden", ["collection", "field"])
def test_a_refusal_names_only_what_the_writer_could_read_as_an_inverse(store, tmp_path, monkeypatch, hidden):
    """Naming or counting an unreadable referrer would tell the writer what they may not read."""
    sites(store)
    diary(store, PROTECTED)
    log = PROTECTED if hidden == "collection" else PROTECTED.replace(
        "type: string,", "type: string, classification: location,")
    create(store, LOG, collection_text(LOG, "Log", "title", "    title: {type: string, required: true}\n" + log),
           "Log")
    append(store, ENTRIES[1], {"title": "b", "site": "north"}, collection=LOG)
    write_scope(store.root, paths="Records/Log/**" if hidden == "collection" else "Records/Elsewhere/**")
    writer = _record_writer(store, tmp_path, monkeypatch)
    alone = refused_retract(store, NORTH, who=writer)
    assert alone["details"]["referrers"] == [] and alone["details"]["others"] is True
    assert "Log" not in str(alone) and LOG not in str(alone)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    both = refused_retract(store, NORTH, who=writer)
    assert both["details"]["referrers"] == [{"collection": DIARY, "title": "Diary", "count": 1}]
    assert both["details"]["others"] is True
    assert "Log" not in str(both) and LOG not in str(both)
    assert "principal who can write" in str(both)


def test_removing_the_declaration_lifts_the_protection(store):
    """The repair the refusal names has to work."""
    sites(store)
    diary(store, PROTECTED)
    append(store, ENTRIES[0], {"title": "a", "site": "north"})
    refused_retract(store, NORTH)
    revise(store, DIARY, diary_text(reference()))
    retract(store, NORTH)
