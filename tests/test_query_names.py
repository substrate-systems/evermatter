"""A query's column names: what is read through case, a plural or a slip, what is refused, and the id of a row."""

import dataclasses

import pytest
from test_collection_store_service import call
from test_collection_store_service import service as service
from test_collection_store_writer import manifest_path
from test_records_query_fields_and_link_paths import append

from evermatter import page_ids, query_names
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError

FIELDS = ("title", "received_on", "measurement", "quarter_2", "contract", "notes", "owner")


def manifest(*fields):
    return dataclasses.make_dataclass("Manifest", ["semantic_profile", "schema"])(
        "records", dataclasses.make_dataclass("Schema", ["fields"])(dict.fromkeys(fields or FIELDS)))


def read(query, *fields):
    return query_names.read(manifest(*fields), query, keys_of=lambda asked: {
        one: ["key-1"] for one in asked if one.startswith("abcdefg.")})


def same(query, *fields):
    """Whether the query reaches the rows as it was given, with no note."""
    shaped = read(query, *fields)
    return shaped.query == query and shaped.note is None


@pytest.mark.parametrize("asked,column", [
    ("Title", "title"), ("received-on", "received_on"), ("Received On", "received_on"), ("note", "notes"),
    ("titles", "title"), ("recieved_on", "received_on"), ("measurment", "measurement"), ("measuremment", "measurement"),
])
def test_a_name_with_one_meaning_is_read(asked, column):
    shaped = read({"filters": [{"column": asked, "op": "eq", "value": "x"}], "sort_by": asked, "columns": [asked],
                   "aggregate": f"distinct:{asked}"})
    assert shaped.query == {"filters": [{"column": column, "op": "eq", "value": "x"}], "sort_by": column,
                            "columns": [column], "aggregate": f"distinct:{column}"}


@pytest.mark.parametrize("asked,column", [
    ("recieved_on", "received_on"), ("Received On", "received_on"), ("note", "notes"), ("MASSE", "maße"),
])
def test_every_name_that_was_not_the_columns_own_is_named(asked, column):
    assert read({"columns": [asked]}, column).note == f"Column {asked!r} was read as {column!r}."


@pytest.mark.parametrize("asked,column", [
    ("q_1_1", "q_11"), ("q11", "q_1_1"), ("release 1 10", "release_11_0"), ("step_12", "step_1_2"), ("area_2", "area_\u00b2"),
])
def test_other_numbers_are_another_column(asked, column):
    with_it = {"filters": [{"column": asked, "op": "eq", "value": "x"}]}
    assert same(with_it, column, "title")
    assert read({"columns": ["title", asked]}, column, "title").query["columns"] == ["title"]


def test_the_same_numbers_in_another_spelling_are_the_same_column():
    assert read({"sort_by": "Quarter-2"}).query == {"sort_by": "quarter_2"}


@pytest.mark.parametrize("query", [
    {"aggregate": "distinct:  title "}, {"aggregate": " count"}, {"aggregate": "sum:"}, {"columns": []},
    {"columns": ["title", "owner", "title"]}, {"columns": ["owner", "title"], "sort_by": "title"},
    {"filters": [{"column": "title", "value": "x"}, "no filter", {"op": "eq"}]}, {"filters": None, "columns": None},
])
def test_a_query_whose_names_are_exact_is_handed_on_untouched(query):
    assert same(query)


def test_only_the_name_that_was_read_changes():
    shaped = read({"aggregate": "distinct: Titles ", "columns": ["title", "Title", "notes", "title"]})
    assert shaped.query == {"aggregate": "distinct: title ", "columns": ["title", "title", "notes", "title"]}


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
    assert same(query)


def test_the_identity_of_a_row_does_not_answer_for_absent_columns():
    for identity in (["record_id"], ["item_version", "id"], ["record_id", "item_version"]):
        shaped = read({"columns": ["colour", *identity]})
        assert shaped.query == {"columns": ["colour"]} and shaped.note is None


def test_the_id_of_a_row_filters_and_needs_no_column():
    shaped = read({"columns": ["id", "title"], "filters": [{"column": "id", "op": "eq", "value": "abcdefg.hijk"}]})
    assert shaped.query == {"columns": ["title"], "filters": [{"column": "record_id", "op": "in", "value": ["key-1"]}]}
    assert shaped.note is None
    assert read({"columns": ["id"]}).query == {"columns": ["record_id"]}


def test_an_older_id_and_an_id_written_as_its_two_parts_find_the_row():
    for value in ("abcdefg.zzzz", '{"record_id": "key-1", "item_version": "v1"}'):
        asked = []
        query_names.read(manifest(), {"filters": [{"column": "id", "value": value}]},
                         keys_of=lambda ids: asked.extend(ids) or {})
        assert len(asked) == 1 and page_ids.is_page_id(asked[0])


def test_an_id_that_no_readable_row_has_is_named():
    shaped = read({"filters": [{"column": "id", "op": "in", "value": ["gone234.abcd", "abcdefg.hijk"]}]})
    assert shaped.query["filters"] == [{"column": "record_id", "op": "in", "value": ["key-1"]}]
    assert shaped.note == "No row that you can read has the id 'gone234.abcd'."
    assert read({"filters": [{"column": "id", "value": "gone234.abcd"}]}).query["filters"] == [
        {"column": "record_id", "op": "in", "value": [""]}]


@pytest.mark.parametrize("given", [
    {"value": "kitchen"}, {"value": "Alder note"}, {"value": 7}, {"value": None}, {}, {"value": ""},
    {"value": "0f6c1f0e-52a7-4f0c-9d43-0d5f3c1b2a11"}, {"value": '{"record_id": "key-1"}'}, {"value": '{"other": 1}'},
    {"op": "contains", "value": "abcdefg"}, {"op": "ne", "value": "abcdefg.hijk"}, {"op": "in", "value": []},
    {"op": "in", "value": ["abcdefg.hijk", "kitchen"]}, {"op": "in", "value": "abcdefg.hijk"},
    {"op": "in", "value": ["abcdefg.hijk"] * 101},
])
def test_a_filter_on_the_id_that_names_no_row_id_is_left_to_its_refusal(given):
    query = {"filters": [{"column": "id", **given}]}
    assert same(query)
    assert "eq and one id" in read(query).hints["id"]


def test_all_the_ids_of_a_query_are_looked_up_at_once():
    asked = []

    def keys_of(ids):
        asked.append(ids)
        return {}

    query_names.read(manifest(), {"filters": [
        {"column": "id", "op": "in", "value": ["aaaaaaa.aaaa", "bbbbbbb.bbbb"]},
        {"column": "id", "op": "eq", "value": "aaaaaaa.aaaa"}]}, keys_of=keys_of)
    assert asked == [["aaaaaaa.aaaa", "bbbbbbb.bbbb"]]


def test_a_declared_id_field_stays_the_field_and_row_id_names_the_row():
    shaped = read({"filters": [{"column": "id", "op": "eq", "value": "7"},
                               {"column": "row_id", "op": "eq", "value": "abcdefg.hijk"}]}, "id", "title")
    assert shaped.query["filters"] == [{"column": "id", "op": "eq", "value": "7"},
                                       {"column": "record_id", "op": "in", "value": ["key-1"]}]


def test_a_field_named_as_the_id_in_another_case_wins_wherever_it_is_asked():
    shaped = read({"filters": [{"column": "id", "op": "eq", "value": "7"}], "sort_by": "id", "columns": ["id", "title"]},
                  "ID", "title")
    assert shaped.query == {"filters": [{"column": "ID", "op": "eq", "value": "7"}], "sort_by": "ID",
                            "columns": ["ID", "title"]}
    assert shaped.note == "Column 'id' was read as 'ID'."


def test_the_id_of_a_row_is_no_near_name_of_a_field_and_sorts_nothing():
    assert same({"sort_by": "id"}, "ids", "title")
    assert "only a filter reads" in read({"sort_by": "id"}, "ids", "title").hints["id"]


def test_rows_without_an_id_say_so_when_it_is_asked_for():
    shaped = query_names.read(manifest(), {"columns": ["id", "title"]}, row_ids=False, keys_of=None)
    assert shaped.query == {"columns": ["title"]} and shaped.note.startswith("There is no column 'id' that you can read")
    query = {"filters": [{"column": "id", "op": "eq", "value": "abcdefg.hijk"}]}
    assert query_names.read(manifest(), query, row_ids=False, keys_of=None).query == query


def test_the_nearest_column_belongs_to_the_name_that_resembles_it():
    hints = read({"filters": [{"column": "xyz"}], "sort_by": "mesurements"}).hints
    assert hints == {"mesurements": "the nearest is 'measurement'"}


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
    gone = query(filters=[{"column": "id", "op": "eq", "value": "zzzzzzz.zzzz"}])
    assert gone["rows"] == [] and gone["column_note"] == "No row that you can read has the id 'zzzzzzz.zzzz'."
    with pytest.raises(OpError, match="'id' is not available .*eq and one id.*readable columns: .*mood"):
        query(filters=[{"column": "id", "op": "eq", "value": "day one"}])
    with pytest.raises(OpError, match="'moodx' is not available .*the nearest is 'mood'; readable columns"):
        query(filters=[{"column": "moodx", "op": "eq", "value": "rain"}])
    with pytest.raises(OpError, match="'humour' is not available in the safe projection; readable columns"):
        query(filters=[{"column": "humour", "op": "eq", "value": "x"}], sort_by="moodx")
    with pytest.raises(OpError, match="'moodx' is not available .*the nearest is 'mood'; readable columns"):
        query(columns=["moodx", "record_id"])
    page = query(columns=["Title", "weather"], sort_by="Title", limit=1)
    rest = query(columns=["Title", "weather"], sort_by="Title", limit=1, continuation=page["continuation"])
    assert [row["title"] for row in page["rows"] + rest["rows"]] == ["day one", "day two"] and rest["column_note"]


def test_a_collection_with_an_id_field_of_its_own_shows_the_rows_id_as_row_id_whatever_is_asked(service):
    from test_collection_row_references import DIARY, diary_text

    root = service.root
    call(root, "record_memory", action="create", manifest_path=manifest_path().replace("Work", "Diary"),
         manifest_text=diary_text("    id: {type: string}\n"), why="create")
    append(root, DIARY, {"title": "day one", "id": "d-1"})

    def query(**more):
        return call(root, "record_memory", action="query", collection=DIARY, **more)["rows"]

    (whole,), (named,) = query(), query(columns=["title"])
    assert whole["id"] == "d-1" and "id" not in named and named["row_id"] == whole["row_id"]
    assert [row["title"] for row in query(filters=[{"column": "row_id", "value": named["row_id"]}])] == ["day one"]
    assert [row["title"] for row in query(filters=[{"column": "id", "value": "d-1"}])] == ["day one"]


def test_the_rows_of_a_dataset_carry_no_id_and_the_reply_says_so(tmp_path):
    from evermatter.record_memory import record_memory

    folder = tmp_path / "Knowledge Base/Records/Meters"
    folder.mkdir(parents=True)
    (folder / "readings.json").write_text('[{"reading_id": "m-1", "value": 1}]', encoding="utf-8")
    (folder / "_collection.md").write_text(
        "---\ntype: collection\nexomem_id: 6a1f0c3e-52b4-4f0e-8d7a-2c9e1b5d4a71\ntitle: Meter readings\n"
        "semantic_profile: records\ncollection_version: 1\nschema_version: 1\nlifecycle: active\nstorage:\n"
        "  strategy: dataset\n  source: readings.json\n  format_version: 1\nitem_schema:\n  natural_key: [reading_id]\n"
        "  fields:\n    reading_id: {type: string, required: true}\n    value: {type: number}\n---\n", encoding="utf-8")

    def query(**asked):
        return record_memory(tmp_path, "query", collection="Knowledge Base/Records/Meters/_collection.md", **asked)

    answer = query(columns=["id", "value"])
    assert answer["rows"][0]["value"] == 1 and "id" not in answer["rows"][0]
    assert answer["column_note"].startswith("There is no column 'id' that you can read")
    with pytest.raises(OpError, match="'id' is not available .*readable columns: .*reading_id"):
        query(filters=[{"column": "id", "op": "eq", "value": "abcdefg.hijk"}])
