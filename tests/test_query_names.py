"""A query's column names: what is read through case, a plural or a slip, what is refused, and the id of a row."""

import dataclasses

import pytest
from test_collection_store_service import call
from test_collection_store_service import service as service
from test_collection_store_writer import manifest_path
from test_records_query_fields_and_link_paths import append

from evermatter import query_names
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError

FIELDS = ("title", "received_on", "measurement", "quarter_2", "contract", "notes", "owner")


def manifest(*fields):
    return dataclasses.make_dataclass("Manifest", ["semantic_profile", "schema"])(
        "records", dataclasses.make_dataclass("Schema", ["fields"])(dict.fromkeys(fields or FIELDS)))


def read(query, *fields):
    return query_names.read(manifest(*fields), query, keys_of=lambda item_id: {"abcdefg.hijk": ["key-1"]}.get(item_id, []))


@pytest.mark.parametrize("asked,column", [
    ("Title", "title"), ("received-on", "received_on"), ("Received On", "received_on"), ("note", "notes"),
    ("titles", "title"), ("recieved_on", "received_on"), ("measurment", "measurement"), ("measuremment", "measurement"),
])
def test_a_name_with_one_meaning_is_read(asked, column):
    shaped = read({"filters": [{"column": asked, "op": "eq", "value": "x"}], "sort_by": asked, "columns": [asked],
                   "aggregate": f"distinct:{asked}"})
    assert shaped.query == {"filters": [{"column": column, "op": "eq", "value": "x"}], "sort_by": column,
                            "columns": [column], "aggregate": f"distinct:{column}"}


def test_a_slip_is_named_and_another_case_is_not():
    assert read({"columns": ["recieved_on"]}).note == "Column 'recieved_on' was read as 'received_on'."
    assert read({"columns": ["Received On"]}).note is None


@pytest.mark.parametrize("asked", ["quarter_1", "contact", "contrbct", "ontract", "oewnr", "tilte", "measuremen7"])
def test_another_letter_another_digit_or_a_short_word_is_no_slip(asked):
    query = {"filters": [{"column": asked, "op": "eq", "value": "x"}]}
    assert read(query).query == query


def test_two_near_columns_are_both_named():
    with pytest.raises(collections.CollectionError) as caught:
        read({"sort_by": "recieved_on"}, "received_on", "received on")
    assert "can mean received on, received_on; name one" in caught.value.reason


def test_a_column_asked_for_that_does_not_exist_is_left_out_and_said():
    shaped = read({"columns": ["title", "colour"]})
    assert shaped.query["columns"] == ["title"]
    assert shaped.note.startswith("There is no column 'colour' that you can read, so the rows leave it out. Columns: ")


def test_a_query_for_absent_columns_alone_is_left_to_its_refusal():
    query = {"columns": ["colour", "weight"]}
    assert read(query).query == query and read(query).note is None


def test_the_id_of_a_row_filters_and_needs_no_column():
    shaped = read({"columns": ["id", "title"], "filters": [{"column": "id", "op": "eq", "value": "abcdefg.hijk"}]})
    assert shaped.query == {"columns": ["title"], "filters": [{"column": "record_id", "op": "in", "value": ["key-1"]}]}
    assert read({"columns": ["id"]}).query == {"columns": ["record_id"]}
    assert read({"filters": [{"column": "id", "op": "in", "value": ["gone234.abcd"]}]}).query["filters"] == [
        {"column": "record_id", "op": "in", "value": [""]}]
    with pytest.raises(collections.CollectionError, match="eq and one id"):
        read({"filters": [{"column": "id", "op": "contains", "value": "abc"}]})


def test_a_declared_id_field_stays_the_field_and_row_id_names_the_row():
    shaped = read({"filters": [{"column": "id", "op": "eq", "value": "7"},
                               {"column": "row_id", "op": "eq", "value": "abcdefg.hijk"}]}, "id", "title")
    assert shaped.query["filters"] == [{"column": "id", "op": "eq", "value": "7"},
                                       {"column": "record_id", "op": "in", "value": ["key-1"]}]


def test_a_saved_view_and_an_expanded_child_keep_their_own_names():
    for query in ({"view": "Open", "columns": ["Title"]}, {"expand_child": "visits", "columns": ["Title"]}):
        assert read(query) == query_names.Reading(query)


def test_a_stored_collection_answers_by_id_and_says_what_it_does_not_have(service):
    from test_collection_row_references import DIARY, diary_text

    root = service.root
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Diary"),
         manifest_text=diary_text("    mood: {type: string}\n"), why="create")
    for title, mood in (("day one", "calm"), ("day two", "tense")):
        append(root, DIARY, {"title": title, "mood": mood})

    def query(**more):
        return call(root, "record_memory", action="query", collection=DIARY, **more)

    first = query(columns=["id", "Title", "weather"], filters=[{"column": "moods", "op": "eq", "value": "calm"}])
    assert [row["title"] for row in first["rows"]] == ["day one"]
    assert "was read as 'mood'" in first["column_note"] and "no column 'weather' that you can read" in first["column_note"]
    row = first["rows"][0]
    again = query(columns=["mood"], filters=[{"column": "id", "op": "eq", "value": row["id"]}])
    assert [found["mood"] for found in again["rows"]] == ["calm"] and "column_note" not in again
    assert query(filters=[{"column": "id", "op": "eq", "value": "zzzzzzz.zzzz"}])["rows"] == []
    with pytest.raises(OpError, match="'moodx' is not available .*the nearest is 'mood'; readable columns"):
        query(filters=[{"column": "moodx", "op": "eq", "value": "rain"}])
    page = query(columns=["Title", "weather"], sort_by="Title", limit=1)
    rest = query(columns=["Title", "weather"], sort_by="Title", limit=1, continuation=page["continuation"])
    assert [row["title"] for row in page["rows"] + rest["rows"]] == ["day one", "day two"] and rest["column_note"]
