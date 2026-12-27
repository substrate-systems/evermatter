import pytest
from test_collection_store_writer import CID  # noqa: F401
from test_collection_store_writer import store as store
from test_record_memory_query_route import refusal, tool
from test_records_title_lookup import TWIN, add, create, lookup  # noqa: F401
from test_records_title_lookup import owner as owner

from evermatter import row_name_index
from evermatter.collection_store import connection, runtime


@pytest.fixture
def books(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connection, "store_path", lambda _: store.handle.path)
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    create(store, CID, "Shelf", title_lookup=False, indexed=False)
    create(store, TWIN, "Volumes")
    return store


def test_typed_spelling_first_and_all_namesakes_page_once(books):
    add(books, CID, "First", "The Lantern's Hour")
    add(books, TWIN, "Second", "lanterns hour")
    add(books, TWIN, "Third", "LANTERNS HÓUR")
    for title in ("1984", "One two three four five six seven eight nine ten eleven twelve"):
        add(books, CID, title, title)
    add(books, TWIN, "Signs", "!!!")
    assert row_name_index.run_pass(books.root)
    first = lookup(books, title="lanterns hour", limit=1)
    assert first["coverage"] == "complete", first
    assert first["matches"][0]["title"] == "lanterns hour"
    more = lookup(books, title="lanterns hour", limit=1, continuation=first["next_cursor"])
    last = lookup(books, title="lanterns hour", limit=1, continuation=more["next_cursor"])
    assert "next_cursor" not in last
    assert {row["details"]["edition"] for row in more["matches"] + last["matches"]} == {"First", "Third"}
    assert lookup(books, title="the lanterns hour", collection="Shelf")["matches"][0]["field"] == "work_name"
    for title in ("1984", "One two three four five six seven eight nine ten eleven twelve", "!!!"):
        row, = lookup(books, title=title)["matches"]
        assert row["title"] == title and row["record_ref"]


def test_behind_declared_answer_and_change_of_source_between_pages(books):
    add(books, TWIN, "First")
    add(books, TWIN, "Second")
    first = lookup(books, limit=1)
    assert first["coverage"] == "partial" and first["matches"][0]["details"]["edition"]
    miss = lookup(books, title="the glass harbor")
    assert "try again" in miss["summary"].lower() and "still" in miss["summary"].lower()
    assert "no matching" not in miss["summary"].lower() and "title_lookup" not in miss["summary"]
    assert row_name_index.run_pass(books.root)
    result = refusal(books, "record_memory", action="find_title", title="The Glass Harbor",
                     limit=1, continuation=first["next_cursor"])
    assert result["code"] == "QUERY_CURSOR_STALE"


def test_a_shared_value_counts_by_field_and_gives_each_spelling(books):
    for n in range(6):
        add(books, CID, str(n), "Dawn" if n % 2 else "DAWN")
    assert row_name_index.run_pass(books.root)
    result = lookup(books, title="dawn")
    assert not result["matches"]
    shared, = result["shared"]
    assert shared["rows"] == 6 and shared["field"] == "work_name"
    assert set(shared["filters"][0]["value"]) == {"DAWN", "Dawn"}
    rows = tool(books, "record_memory", action="query", collection=shared["collection"]["ref"],
                filters=shared["filters"])["rows"]
    assert {row["edition"] for row in rows} == set("012345")


def test_declared_title_still_shows_five_rows_and_a_call_for_the_rest(books):
    from test_row_name_recall import entries, recall

    for n in range(7):
        add(books, TWIN, f"Copy {n}", "North Quay Inn")
    assert row_name_index.run_pass(books.root)
    result = recall(books.root, "tell me about north quay inn")
    entry, = entries(result)
    assert len(entry["rows"]) == 5 and entry["matched"]["rows"] == 7
    args = result["next_action"]["args"]
    assert args["title"] == "north quay inn"
    assert len(lookup(books, title=args["title"], collection=args["collection"])["matches"]) == 7


def test_a_shared_key_part_pages_until_the_generation_changes(books):
    from test_records_title_lookup import manifest

    cid = "ed31b20a-b122-4974-9ec0-6a96476a28c3"
    declaration = manifest(cid, "Visits", title_lookup=False, indexed=False)
    books.create_collection("Knowledge Base/Records/Visits/_collection.md",
                            declaration.replace("[edition]", "[work_name, edition]"), why="Log visits", scaffold=False)
    for n in range(8):
        add(books, cid, str(n), "North Quay Inn")
    assert row_name_index.run_pass(books.root)
    first = lookup(books, title="north quay inn", limit=3)
    second = lookup(books, title="north quay inn", limit=3, continuation=first["next_cursor"])
    assert [row["details"]["edition"] for row in first["matches"] + second["matches"]] == list("012345")
    add(books, cid, "8", "North Quay Inn")
    assert row_name_index.run_pass(books.root)
    result = refusal(books, "record_memory", action="find_title", title="north quay inn",
                     limit=3, continuation=second["next_cursor"])
    assert result["code"] == "QUERY_CURSOR_STALE"
