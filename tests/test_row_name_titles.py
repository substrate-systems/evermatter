import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from test_collection_store_writer import CID  # noqa: F401
from test_collection_store_writer import store as store
from test_record_memory_query_route import refusal, tool
from test_records_title_lookup import TITLE, TWIN, add, create, lookup, manifest  # noqa: F401
from test_records_title_lookup import owner as owner

from evermatter import records_digest, row_name_index, row_name_recall
from evermatter.collection_store import connection, runtime

THIRD = "ed31b20a-b122-4974-9ec0-6a96476a28c3"


@pytest.fixture
def books(store, monkeypatch):  # noqa: F811
    monkeypatch.setattr(connection, "store_path", lambda _: store.handle.path)
    monkeypatch.setattr(runtime, "admitted", lambda _: True)
    settings = records_digest.settings_for
    monkeypatch.setattr(records_digest, "settings_for", lambda root: replace(settings(root), deadline_s=60.0))
    monkeypatch.setattr(row_name_recall, "SECONDS", 60.0)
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


def damage(root, table):
    """Overwrite the first page of one table. Opening the index does not read it, so only a lookup meets the damage."""
    path = row_name_index.sidecar_path(root)
    with closing(sqlite3.connect(path)) as index:
        index.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size, = index.execute("PRAGMA page_size").fetchone()
        page, = index.execute("SELECT rootpage FROM sqlite_schema WHERE name=?", (table,)).fetchone()
    with path.open("r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xff" * size)


@pytest.mark.parametrize("table", ["counts", "names"])
def test_a_damaged_index_leaves_the_declared_titles_and_one_pass_builds_it_again(books, monkeypatch, table):
    add(books, TWIN, "First")
    add(books, CID, "Second", "The Lantern's Hour")
    assert row_name_index.run_pass(books.root)
    damage(books.root, table)
    asked = []
    monkeypatch.setattr(row_name_index, "request_pass", asked.append)
    found = lookup(books)
    assert found["coverage"] == "partial" and [row["title"] for row in found["matches"]] == ["The Glass Harbor"]
    assert "did not fully check" in found["summary"] and asked
    # The mark in the file tells another process of the damage. A process that starts now builds the file in one pass too.
    for marked in (True, False):
        if not marked:
            row_name_index._DAMAGED.clear()
        for title in ("gannet", "lanterns hour"):
            missed = lookup(books, title=title)
            assert not missed["matches"] and "may still be stored" in missed["summary"], (marked, title)
        assert row_name_index.damaged(books.root) == marked, "a marked file was read again"
    assert row_name_index.run_pass(books.root)
    with closing(sqlite3.connect(row_name_index.sidecar_path(books.root))) as index:
        assert index.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert [row["title"] for row in lookup(books, title="lanterns hour")["matches"]] == ["The Lantern's Hour"]
    assert lookup(books)["coverage"] == "complete"


def test_a_damaged_index_that_takes_no_mark_is_not_read_again_here(books):
    add(books, CID, "Second", "The Lantern's Hour")
    assert row_name_index.run_pass(books.root)
    damage(books.root, "names")
    with closing(sqlite3.connect(row_name_index.sidecar_path(books.root), isolation_level=None)) as index:
        index.execute("BEGIN IMMEDIATE")
        assert lookup(books, title="lanterns hour")["matches"] == []
        assert index.execute("PRAGMA user_version").fetchone() == (row_name_index.SCHEMA_VERSION,)
        # This title has no count, so its search would not meet the damage.
        assert "may still be stored" in lookup(books, title="gannet")["summary"]


@pytest.mark.parametrize("part", ["TABLE counts", "INDEX by_spelling", "TRIGGER added"])
def test_an_index_that_lacks_a_part_is_behind_until_one_pass_builds_it_again(books, monkeypatch, part):
    add(books, CID, "Second", "The Lantern's Hour")
    assert row_name_index.run_pass(books.root)
    with closing(sqlite3.connect(row_name_index.sidecar_path(books.root))) as index:
        index.execute(f"DROP {part}")
    asked = []
    monkeypatch.setattr(row_name_index, "request_pass", asked.append)
    missed = lookup(books, title="lanterns hour")
    assert not missed["matches"] and "may still be stored" in missed["summary"] and asked
    assert row_name_index.run_pass(books.root)
    found = lookup(books, title="lanterns hour")
    assert found["coverage"] == "complete" and [row["title"] for row in found["matches"]] == ["The Lantern's Hour"]


def test_a_recall_that_meets_the_damage_asks_for_a_new_index(books, monkeypatch):
    add(books, CID, "Second", "The Quiet Lantern Hour")
    assert row_name_index.run_pass(books.root)
    damage(books.root, "counts")
    asked = []
    monkeypatch.setattr(row_name_index, "request_pass", asked.append)

    def find():
        with records_digest.open_reads(books.root) as reads:
            return row_name_recall.find(books.root, ("", "the quiet lantern hour"), reads, 60)

    assert find().found.state == "incomplete" and asked
    assert row_name_index.run_pass(books.root)
    assert find().groups


def test_the_title_as_typed_goes_before_its_form_without_the_article(books):
    for n in range(6):
        add(books, CID, str(n), "Long Night")
    add(books, CID, "own", "The Long Night")
    assert row_name_index.run_pass(books.root)
    result = lookup(books, title="The Long Night")
    assert [row["title"] for row in result["matches"]] == ["The Long Night"]
    # The reply counts the others and gives the call that lists them.
    assert [item["rows"] for item in result["shared"]] == [7]
    assert "skips" not in result["summary"]
    assert lookup(books, title="Long Night")["shared"][0]["rows"] == 7


def test_rows_without_the_article_follow_the_whole_title_on_every_page(books):
    for edition, title in [("a", "Lantern's Hour"), ("b", "The Lantern's Hour"), ("c", "lanterns hour"),
                           ("d", "the lanterns hour")]:
        add(books, CID, edition, title)
        add(books, TWIN, edition, title)
    assert row_name_index.run_pass(books.root)
    whole = lookup(books, title="the lanterns hour")
    assert [row["title"] for row in whole["matches"]] == ["the lanterns hour"] * 2 + ["The Lantern's Hour"] * 2 + [
        "Lantern's Hour", "lanterns hour"] * 2
    assert whole["coverage"] == "complete"
    rows, more = [], {}
    while True:
        page = lookup(books, title="the lanterns hour", limit=1, **more)
        rows += page["matches"]
        if "next_cursor" not in page:
            break
        more = {"continuation": page["next_cursor"]}
    assert rows == whole["matches"]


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


@pytest.mark.parametrize("declared", [True, False])
def test_a_list_in_a_key_is_shown_and_stops_no_other_match(books, declared):
    """The failure this catches: one collection with a list in its key made each search that met it unavailable."""
    declaration = manifest(THIRD, "Prints", title_lookup=declared, indexed=declared)
    books.create_collection(
        "Knowledge Base/Records/Prints/_collection.md",
        declaration.replace("[edition]\n  fields:", "[edition, languages]\n  fields:").removesuffix("---\n")
        + "    languages: {type: array, items: {type: string}, required: true}\n---\n", why="Start the catalogue", scaffold=False)
    books.append_record(THIRD, item={"work_name": TITLE, "edition": "Third", "languages": ["en", "et"]}, why="Catalogue a work")
    add(books, TWIN, "Second")
    if declared:
        behind = lookup(books)
        assert {row["details"]["edition"]: row["details"] for row in behind["matches"]} == {
            "Second": {"edition": "Second"}, "Third": {"edition": "Third", "languages": ["en", "et"]}}, behind
    add(books, CID, "First")
    assert row_name_index.run_pass(books.root)
    found = lookup(books)
    assert found["coverage"] == "complete", found
    assert {row["collection"]["title"]: row["details"] for row in found["matches"]} == {
        "Shelf": {"edition": "First"}, "Volumes": {"edition": "Second"},
        "Prints": {"edition": "Third", "languages": ["en", "et"]}}


def test_a_shared_key_part_pages_until_the_generation_changes(books):
    cid = THIRD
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


def test_exact_matches_and_their_lookahead_skip_other_spellings(books, monkeypatch):
    from contextlib import contextmanager

    for edition, title in [("First", TITLE), ("Second", TITLE), ("Third", TITLE.lower())]:
        add(books, TWIN, edition, title)
    assert row_name_index.run_pass(books.root)
    statements, snapshot = [], row_name_index.snapshot

    @contextmanager
    def traced(*args):
        with snapshot(*args) as index:
            index.db.set_trace_callback(statements.append)
            yield index

    monkeypatch.setattr(row_name_index, "snapshot", traced)
    first = lookup(books, limit=1)
    assert [row["details"]["edition"] for row in first["matches"]] == ["First"]
    assert not any("spelling<>" in sql for sql in statements), statements
    statements.clear()
    second = lookup(books, limit=1, continuation=first["next_cursor"])
    probe, = [sql for sql in statements if "spelling<>" in sql]
    assert probe.endswith("LIMIT 1")
    third = lookup(books, limit=1, continuation=second["next_cursor"])
    assert [row["details"]["edition"] for row in second["matches"] + third["matches"]] == ["Second", "Third"]
    assert "next_cursor" not in third


@pytest.mark.parametrize("failure", ["stale name", "damaged projection", "oversized row", "oversized shared value"])
def test_a_bad_collection_does_not_hide_matches_in_others(books, monkeypatch, failure):
    from evermatter.collection_store import title_lookup

    add(books, TWIN, "First")
    add(books, TWIN, "Second")
    if failure == "oversized row":
        add(books, CID, "x" * 8000)
    elif failure in ("stale name", "damaged projection"):
        add(books, CID, "First", "A Lantern Under Snow")
    else:
        for i in range(6):
            add(books, CID, str(i), TITLE + "!" * (210 + i))
    assert row_name_index.run_pass(books.root)
    if failure == "stale name":
        with closing(sqlite3.connect(row_name_index.sidecar_path(books.root))) as index, index:
            index.execute("INSERT INTO names SELECT ?,collection,field,row_id,?,flags FROM names "
                          "WHERE collection=? AND field='work_name' LIMIT 1", ("the glass harbor", TITLE, CID))
    elif failure == "damaged projection":
        books.connection.execute("UPDATE query_projection_mappings SET plan_hash='' WHERE collection_id=?", (CID,))
    elif failure == "oversized row":
        monkeypatch.setattr(title_lookup, "_PAGE_WIRE_BYTES", 4000)
    else:
        # Keep the healthy match in budget while exhausting the shared-value filter itself.
        monkeypatch.setattr(title_lookup, "_PAGE_WIRE_BYTES", 1000)
    first = lookup(books, limit=1)
    assert first["coverage"] == "partial", first
    assert "did not fully check 1 Records collection" in first["summary"]
    named = failure != "damaged projection"  # Read before the search, so it is named only when nothing was found.
    assert ('Search "Shelf" directly' in first["summary"]) == named
    assert [row["details"]["edition"] for row in first["matches"]] == ["First"]
    second = lookup(books, limit=1, continuation=first["next_cursor"])
    assert second["coverage"] == "partial" and ('Search "Shelf" directly' in second["summary"]) == named, second
    if not named:
        assert 'Search "Shelf" directly' in lookup(books, title="No such title")["summary"]
    assert [row["details"]["edition"] for row in second["matches"]] == ["Second"]
    assert "next_cursor" not in second


def test_a_row_that_contradicts_the_index_never_makes_its_title_absent(books):
    """The stored row can be the damaged part, so no pass may take the index from it and end the doubt."""
    add(books, CID, "First", TITLE)
    assert row_name_index.run_pass(books.root)
    with closing(sqlite3.connect(row_name_index.sidecar_path(books.root))) as index, index:
        index.execute("UPDATE names SET spelling=? WHERE collection=? AND field=?", (TITLE + "!", CID, "work_name"))
    for _ in range(2):
        found = lookup(books)
        assert not found["matches"] and found["coverage"] != "complete", found
        assert 'Search "Shelf" directly' in found["summary"], found
        row_name_index.run_pass(books.root)


def test_a_list_in_the_natural_key_tells_namesakes_apart(books):
    declaration = manifest(THIRD, "Prints", title_lookup=False, indexed=False)
    books.create_collection(
        "Knowledge Base/Records/Prints/_collection.md",
        declaration.replace("[edition]\n  fields:", "[edition, markings]\n  fields:").removesuffix("---\n")
        + "    markings: {type: array, items: {type: string}, required: true}\n---\n", why="Start the catalogue", scaffold=False)
    for markings in (["ring"], ["ring", "dot"]):
        books.append_record(THIRD, item={"work_name": TITLE, "edition": "First", "markings": markings}, why="Catalogue a work")
    assert row_name_index.run_pass(books.root)
    found = lookup(books)
    assert found["coverage"] == "complete", found
    assert [row["details"] for row in found["matches"]] == [
        {"edition": "First", "markings": ["ring"]}, {"edition": "First", "markings": ["ring", "dot"]}]
    assert len({row["record_ref"] for row in found["matches"]}) == 2


@pytest.mark.parametrize("encoding", ["json-v1", "typed-v1"])
def test_rows_of_an_older_format_are_found_by_their_title(books, monkeypatch, encoding):
    """A collection keeps the row format that it was made with until it is migrated, which no release does by itself."""
    from evermatter.collection_store import typed_storage

    migrate = typed_storage.migrate_batch

    def installed(conn, collection_id, fields, **kwargs):
        return "ready" if encoding == "json-v1" else migrate(
            conn, collection_id, fields, **{**kwargs, "encoding": encoding})

    with monkeypatch.context() as older:
        older.setattr(typed_storage, "migrate_batch", installed)
        create(books, THIRD, "Archive", title_lookup=False, indexed=False)
    assert typed_storage.collection_encoding(books.connection, THIRD) == encoding
    add(books, THIRD, "Old", TITLE)
    add(books, THIRD, "Older", "the glass harbor")
    add(books, TWIN, "New")
    assert row_name_index.run_pass(books.root)

    found = lookup(books)
    assert found["coverage"] == "complete", found
    assert {row["details"]["edition"] for row in found["matches"]} == {"Old", "Older", "New"}
    only = lookup(books, collection="Archive")
    assert only["coverage"] == "complete" and [row["title"] for row in only["matches"]] == [TITLE, "the glass harbor"]
    editions, cursor = [], {}
    while True:
        page = lookup(books, limit=1, **cursor)
        editions += [row["details"]["edition"] for row in page["matches"]]
        if "next_cursor" not in page:
            break
        cursor = {"continuation": page["next_cursor"]}
    assert sorted(editions) == ["New", "Old", "Older"]
    assert "No row has this title" in lookup(books, title="Never stored")["summary"]
