"""A removal takes marked words out of the record store: rows, history, held entries, imports, files and copies.

Every test searches the bytes and tables of all files with `statement_scan`, before the removal and after it.
People and texts are invented.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
import statement_scan
from statement_store_marks import every
from test_collection_store_derived import DERIVED, PATH, TEXT
from test_collection_store_history import _import_history
from test_collection_store_legacy_import import CONTEXT, _capture, _items
from test_collection_store_removals import (
    add,
    change,
    cold,
    create,
    forget,
    held,
    named,
    retract,
    revise,
    triggers,
)
from test_collection_store_summary import summary_text
from test_collection_store_writer import CID, KEY, OTHER, manifest_path, manifest_text
from test_record_timeline_schema import LAMPS, equipment_manifest

from evermatter import (
    commands,
    mutation_terminal,
    plan_memory,
    planning,
    record_governance,
    record_history,
    records,
)
from evermatter import structured_collections as collections
from evermatter.collection_store import (
    chain,
    connection,
    conversion,
    edit_back,
    history,
    legacy_import,
    legacy_originals,
    log_view,
    replica,
    timeline_index,
    typed_storage,
    views,
)
from evermatter.collection_store.preview import preview_store
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.statement_removal import store, store_history
from evermatter.statement_removal.marks import RemovalRefused
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.report import (
    KEPT_DECLARED,
    KEPT_DERIVED,
    KEPT_FILE,
    KEPT_FOLDER_ROWS,
    KEPT_LETTERS,
    KEPT_PATHS,
    KEPT_TYPE,
    KEPT_UNMARKED,
    KEPT_VALUE,
    LOST_ORIGINAL,
    WAITS_CONVERSION,
    WAITS_COPY,
)
from evermatter.statement_removal.store_marks import Reason, ReceiptText, RowValue, StoreMark
from evermatter.statement_removal.wordings import REMOVED, Wordings

WORDS = "Mira swims"
LOOKALIKE = "John Smithson rows"
THIRD = "33333333-3333-4333-8333-333333333333"


def opened(root):
    return connection.open_writer(connection.store_path(root), lease_check=lambda: True)


@pytest.fixture
def writer(tmp_path):
    root = tmp_path / "vault"
    (root / "Knowledge Base").mkdir(parents=True)
    (root / "Knowledge Base/log.md").write_text("# Existing log\n")
    with opened(root) as handle, library_scope():
        yield CollectionWriter(root, handle)


def settled(writer):
    """The files and the copy that a running service would have written by now."""
    views.drain_pending(writer)
    replica.publish_replica(writer.root, writer.handle, authority_check=lambda: True, deadline=time.monotonic() + 30,
                            force=True)


def remove(writer, words=WORDS, *, marks=None, progress=None, **options):
    return store.remove(writer, CID, every(writer, CID, words) if marks is None else marks, Wordings((words,)),
                        progress=progress or Progress(), authority_check=lambda: True, **options)


def places(writer, words=WORDS):
    """Every file of the memory and of the program's own folder for it that holds the words."""
    return statement_scan.places((writer.root, writer.handle.path.parent), (words,))


def clean(writer, report, words=WORDS):
    assert places(writer, words) == []
    assert report.done and not report.staying, report.as_dict()
    assert words not in json.dumps(report.as_dict()) and words not in json.dumps(report.state)


def lived_in(writer, form="json", profile="records"):
    """A collection with the words in current, earlier and retracted rows, in reasons and in two descriptions."""
    create(writer, form, profile)
    add(writer, f"{WORDS} at noon", body=f"{WORDS} every week. {LOOKALIKE}.\n", why=f"because {WORDS}")
    change(writer, f"{WORDS} at night")
    add(writer, "Second", OTHER, body=f"Quiet. {WORDS}.\n")
    change(writer, "Second", OTHER, body="Quiet.\n")
    if form == "summary":
        add(writer, "Third", THIRD, body=f"{WORDS}.\n")
        retract(writer, THIRD)
    revise(writer, "title: Work", f"title: {WORDS}")
    revise(writer, f"title: {WORDS}", f"title: Work of {WORDS}")
    settled(writer)


# --- every form of a collection ---------------------------------------------------------------------------------


@pytest.mark.parametrize("form,profile", [
    ("json", "records"), ("summary", "records"), (typed_storage.TYPED_V1, "records"),
    (typed_storage.TYPED_V2, "records"), ("json", "planning"), (typed_storage.TYPED_V2, "planning"),
])
def test_no_file_of_the_store_holds_the_words_after_a_removal(writer, form, profile):
    lived_in(writer, form, profile)
    found = places(writer)
    assert any(place.endswith("collections.sqlite:txns") for place in found)
    assert any("_Collections/collections.sqlite" in place for place in found)
    assert any(place.endswith("_history.md") for place in found)
    before = triggers(writer.connection)

    report = remove(writer)

    clean(writer, report)
    assert {"rows cut", "row versions cut", "reasons cut", "descriptions cut"} <= set(report.counts)
    assert ("retracted rows cut" in report.counts) == (form == "summary")
    item = writer._item(CID, KEY)
    assert json.loads(item["values_json"])["title"] == "at night" and item["body"] == f"every week. {LOOKALIKE}.\n"
    assert LOOKALIKE in held(writer.connection)
    whys = [why for why, in writer.connection.execute("SELECT why FROM txns ORDER BY txn_id")]
    assert f"because {WORDS}" not in whys and whys[-1] == REMOVED
    assert triggers(writer.connection) == before
    cold(writer.connection)
    assert change(writer, "Later")["outcome"] == "committed"
    cold(writer.connection)


def test_a_cut_row_can_be_updated_retracted_and_cut_again(writer):
    lived_in(writer, "summary")
    clean(writer, remove(writer))
    change(writer, "A later title")
    change(writer, "A later title", body="Quiet now.\n")
    retract(writer, OTHER)
    clean(writer, remove(writer, LOOKALIKE), LOOKALIKE)
    assert places(writer) == []
    cold(writer.connection)
    assert len({entry.split(":")[0] for entry in named(writer.connection)[0]}) < len(named(writer.connection)[0])


def test_a_value_of_only_the_marked_words_reads_as_removed(writer):
    create(writer)
    add(writer, WORDS, body=f"{WORDS}.\n")
    clean(writer, remove(writer))
    item = writer._item(CID, KEY)
    assert json.loads(item["values_json"])["title"] == REMOVED and item["body"] == f"{REMOVED}\n"
    first = writer.connection.execute("SELECT row_id FROM item_rows").fetchone()[0]
    assert typed_storage.version_values(writer.connection, first, 1) == ({"title": REMOVED}, f"{REMOVED}\n")


def test_the_reason_goes_whole_and_an_unmarked_reason_stays(writer):
    create(writer)
    add(writer, "First", why=f"Quiet talk. {WORDS}.")
    change(writer, "Second", why="Quiet talk.")
    clean(writer, remove(writer))
    whys = [why for why, in writer.connection.execute("SELECT why FROM txns WHERE operation<>'statement_remove'")]
    assert whys == ["capture", REMOVED, "Quiet talk."]


def test_a_long_list_is_written_in_parts(writer, monkeypatch):
    create(writer)
    for number in range(5):
        change(writer, f"Row {number}", why=WORDS) if number else add(writer, "Row", why=WORDS)
    monkeypatch.setattr(mutation_terminal, "CONTROL_RECEIPT_MAX_IDS", 2)
    clean(writer, remove(writer))
    parts = [json.loads(receipt)["counts"] for receipt, in writer.connection.execute(
        "SELECT receipt_json FROM txns WHERE operation='statement_remove' ORDER BY txn_id")]
    assert [(part["part"], part["parts"]) for part in parts] == [(1, 3), (2, 3), (3, 3)]
    cold(writer.connection)


def test_the_totals_grouped_by_a_cut_text_follow_the_row(writer):
    text = summary_text(manifest_text().replace("count: {type: integer}", "count: {type: integer}\n    day: {type: date}"))
    writer.create_collection(manifest_path(), text.removesuffix("---\n") + (
        "rollups:\n  daily:\n    bucket: day\n    timestamp: day\n    group_by: [title]\n"
        "    values:\n      count: [sum, max]\n---\n"), why="capture", scaffold=False)
    writer.append_record(CID, item={"title": f"{WORDS} often", "count": 3, "day": "2026-03-01"}, item_key=KEY, why="capture")
    settled(writer)
    assert any(place.endswith(":rollup_buckets") for place in places(writer))
    clean(writer, remove(writer))
    (groups,), = writer.connection.execute("SELECT groups FROM rollup_buckets").fetchall()
    assert "often" in groups and WORDS not in groups


# --- values that are no text ------------------------------------------------------------------------------------


def counted(writer, *, required=False):
    text = manifest_text().replace("count: {type: integer}", f"count: {{type: integer, required: {str(required).lower()}}}")
    writer.create_collection(manifest_path(), text, why="capture", scaffold=False)
    writer.append_record(CID, item={"title": f"{WORDS} often", "count": 4711}, item_key=KEY, why="capture")
    container, version = writer.current_guards(CID, KEY)
    writer.update_record(CID, item_key=KEY, changes={"count": 4712}, expected_container_hash=container,
                         expected_item_version=version, why="correct")
    marks = [StoreMark(RowValue(KEY, version, 2, ("count",)), str(count)) for version, count in ((1, 4711), (2, 4712))]
    return [*marks, *every(writer, CID, WORDS)]


def test_a_marked_number_becomes_empty_in_the_current_and_the_earlier_version(writer):
    report = remove(writer, marks=counted(writer))
    row, = writer.connection.execute("SELECT row_id FROM item_rows").fetchone()
    versions = [typed_storage.version_values(writer.connection, row, version)[0] for version in (1, 2, 3)]
    assert versions == [{"title": "often"}] * 3
    assert report.done and not report.kept
    cold(writer.connection)


def test_a_number_that_the_row_needs_stays_and_the_sentence_beside_it_goes(writer):
    report = remove(writer, marks=counted(writer, required=True))
    clean(writer, report)
    row, = writer.connection.execute("SELECT row_id FROM item_rows").fetchone()
    versions = [typed_storage.version_values(writer.connection, row, version)[0] for version in (1, 2, 3)]
    assert versions == [{"title": "often", "count": count} for count in (4711, 4712, 4712)]
    assert report.named(report.kept, KEPT_VALUE) == [f"collection {CID} row {KEY}"]


def test_a_marked_number_of_a_retracted_row_becomes_empty(writer):
    create(writer, "summary")
    writer.append_record(CID, item={"title": "Third", "count": 4711}, item_key=KEY, why="capture")
    retract(writer)
    newest = writer._retracted(CID, KEY)["row_version"]
    remove(writer, marks=[StoreMark(RowValue(KEY, newest, newest, ("count",)), "4711")])
    assert "4711" not in held(writer.connection)
    cold(writer.connection)


def test_a_title_that_would_become_the_same_as_another_stays_and_the_body_beside_it_is_cut(writer):
    create(writer)
    add(writer, WORDS, body=f"Quiet. {WORDS}.\n")
    add(writer, f"{WORDS}!", OTHER, body=f"Quiet. {WORDS}.\n")
    marks = [StoreMark(RowValue(key, 1, 1, path), text) for key, path, text in (
        (KEY, ("title",), WORDS), (OTHER, ("title",), f"{WORDS}!"), (OTHER, (), WORDS), (KEY, (), WORDS))]
    report = remove(writer, marks=marks)
    items = [writer._item(CID, key) for key in (KEY, OTHER)]
    assert [json.loads(item["values_json"])["title"] for item in items] == [REMOVED, f"{WORDS}!"]
    assert all(item["body"].startswith("Quiet.") and WORDS not in item["body"] for item in items)
    assert report.named(report.kept, KEPT_VALUE) == [f"collection {CID} row {OTHER}"]
    cold(writer.connection)


def test_a_path_in_a_receipt_stays_and_is_named(writer):
    create(writer)
    add(writer, "First", why=WORDS)
    transition, receipt = writer.connection.execute(
        "SELECT transition_id,receipt_json FROM txns WHERE operation='append'").fetchone()
    path = json.loads(receipt)["affected_paths"][0]
    report = remove(writer, marks=[StoreMark(ReceiptText(transition, ("affected_paths", 0)), path)])
    assert report.named(report.kept, KEPT_PATHS) == [f"collection {CID} event {transition}"]
    assert writer.connection.execute("SELECT receipt_json FROM txns WHERE transition_id=?", (transition,)).fetchone() == (receipt,)
    cold(writer.connection)


def test_a_copy_that_cannot_be_replaced_now_is_open_until_the_next_run(writer, monkeypatch):
    lived_in(writer)
    marks, progress = every(writer, CID, WORDS), Progress()
    settled(writer)
    with monkeypatch.context() as patch:
        patch.setattr(replica, "publish_replica", lambda *_args, **_options: SimpleNamespace(status="deferred"))
        report = remove(writer, marks=marks, progress=progress)
    assert report.named(report.waiting, WAITS_COPY) and not report.done and places(writer)
    clean(writer, remove(writer, marks=marks, progress=progress))


# --- marks that do not fit --------------------------------------------------------------------------------------


@pytest.mark.parametrize("stale", ["a changed row", "another text", "an unknown event", "a removed row version"])
def test_a_mark_that_does_not_fit_changes_nothing(writer, stale):
    lived_in(writer)
    marks = every(writer, CID, WORDS)
    if stale == "a changed row":
        change(writer, "Meanwhile")
    else:
        marks.append(StoreMark({"another text": RowValue(OTHER, 1, 2), "an unknown event": Reason("0" * 24),
                                "a removed row version": RowValue(OTHER, 1, 2, ("elsewhere",))}[stale], WORDS, "Nobody. "))
    before, progress = held(writer.connection), Progress()
    with pytest.raises(RemovalRefused, match="REMOVAL_PAGE_CHANGED") as refused:
        remove(writer, marks=marks, progress=progress)
    assert held(writer.connection) == before
    assert WORDS not in f"{refused.value!r}{refused.value.remediation}{refused.value.__context__!r}"


def test_a_refusal_of_the_store_names_the_place_and_no_text(writer, monkeypatch, caplog):
    lived_in(writer)

    def refuse(*_arguments, **_options):
        logging.getLogger("evermatter.collection_store").warning("refused %s", WORDS)
        raise collections.CollectionError("INVALID_RECORD", f"the value {WORDS} is refused")

    monkeypatch.setattr(CollectionWriter, "update_record", refuse)
    with pytest.raises(RemovalRefused, match="INVALID_RECORD") as refused:
        remove(writer)
    assert refused.value.__context__ is None and refused.value.__cause__ is None
    assert KEY in str(refused.value) and WORDS not in str(refused.value) and WORDS not in caplog.text


# --- the last check before the commit ---------------------------------------------------------------------------


def test_a_removal_with_a_wrong_number_is_undone_as_a_whole(writer, monkeypatch):
    create(writer)
    add(writer, "First", body=f"{WORDS}.\n")
    change(writer, "First", body="Quiet.\n")
    before, real = held(writer.connection), history.removed_event_number
    counted = store_history.numbers

    def wrong(conn, cid):
        events, descriptions = counted(conn, cid)
        return {key: number if WORDS in held(conn) else "0" * 64 for key, number in events.items()}, descriptions

    monkeypatch.setattr(store_history, "numbers", wrong)
    with pytest.raises(chain.StoreChainError, match="differs from what its removal left"):
        forget(writer)
    assert held(writer.connection) == before and history.removed_event_number is real
    cold(writer.connection)
    assert change(writer, "Later")["outcome"] == "committed"


def test_a_cut_that_damages_an_unnamed_event_is_undone_for_a_warm_handle_too(writer, monkeypatch):
    create(writer)
    add(writer, "First", body=f"{WORDS}.\n")
    change(writer, "First", body="Quiet.\n")
    add(writer, "Second", OTHER)
    conn, before = writer.connection, held(writer.connection)
    warm = history.PrefixProofs()
    assert history.verify(conn, CID, proofs=warm)
    replace, calls = store_history.replace_row, []

    def damaging(where, table, stored, key):
        replace(where, table, stored, key)
        calls.append(table)
        if len(calls) == 2:  # The trial cut makes the first change, the real cut the second.
            guard, = conn.execute("SELECT sql FROM sqlite_master WHERE name='txns_append_only_update'").fetchone()
            conn.execute("DROP TRIGGER txns_append_only_update")
            conn.execute("UPDATE txns SET why='other' WHERE txn_id=(SELECT max(txn_id) FROM txns WHERE operation='append')")
            conn.execute(guard)
            # The handle's own proofs, as they are where nothing discarded them during the cut.
            writer.handle.release_cache.history = warm

    with monkeypatch.context() as patch:
        patch.setattr(store_history, "replace_row", damaging)
        with pytest.raises(chain.StoreChainError):
            forget(writer)
    assert len(calls) == 2 and held(conn) == before
    cold(conn)
    assert change(writer, "Later")["outcome"] == "committed"


# --- another writer ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("again", [False, True])
def test_a_write_between_the_new_version_and_the_cut(writer, monkeypatch, again):
    lived_in(writer)
    cut, title = store_history.cut, f"Again {WORDS}" if again else "Meanwhile"

    def after_another(*arguments, **options):
        change(writer, title)
        return cut(*arguments, **options)

    monkeypatch.setattr(store_history, "cut", after_another)
    report = remove(writer)
    assert json.loads(writer._item(CID, KEY)["values_json"])["title"] == title
    cold(writer.connection)
    if again:
        assert report.named(report.staying, KEPT_UNMARKED) == [f"collection {CID} row {KEY}"]
        assert WORDS not in json.dumps(report.as_dict())
    else:
        clean(writer, report)


def test_a_write_before_the_new_version_leaves_the_marked_one_to_the_cut(writer, monkeypatch):
    lived_in(writer)
    renew = store.store_current.renew_row

    def after_another(writer_, cid, key, *arguments):
        change(writer, "Meanwhile", key)
        return renew(writer_, cid, key, *arguments)

    with monkeypatch.context() as patch:
        patch.setattr(store.store_current, "renew_row", after_another)
        report = remove(writer)
    assert json.loads(writer._item(CID, KEY)["values_json"])["title"] == "Meanwhile"
    # The other write kept the body that it did not name, and with it the words.
    assert report.named(report.staying, KEPT_UNMARKED) == [f"collection {CID} row {KEY}"]
    clean(writer, remove(writer))


# --- held entries -----------------------------------------------------------------------------------------------


def refused_write(writer, **changes):
    container, version = writer.current_guards(CID, KEY)
    with pytest.raises(collections.CollectionError) as refused:
        writer.update_record(CID, item_key=KEY, changes=changes, body=f"{WORDS} again.\n", expected_container_hash=container,
                             expected_item_version=version, why=f"since {WORDS}")
    return refused.value


def test_a_held_write_loses_the_words_and_can_still_be_read(writer):
    create(writer)
    add(writer, "First")
    refused_write(writer, title=f"{WORDS} here", count=f"{WORDS} there")
    settled(writer)
    reference, = writer.connection.execute("SELECT held_id FROM held_candidates").fetchone()
    assert any("held" in place.lower() for place in places(writer))
    report = remove(writer)
    clean(writer, report)
    assert report.counts["held entries cut"] == 1
    with writer.read_snapshot():
        row = writer._held(CID, reference)
    assert row["candidate"]["changes"]["title"] == "here" and row["candidate"]["body"] == "again.\n"
    body = bytes(row["held_bytes"]).decode().split("```json\n")[1].removesuffix("\n```\n")
    assert hashlib.sha256(body.encode()).hexdigest() in bytes(row["held_bytes"]).decode()
    cold(writer.connection)


def test_a_held_edit_from_a_cut_version_is_refused_as_changed(writer, monkeypatch):
    from test_collection_store_edit_back import holds, passes

    from evermatter.collection_store import capability

    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.COLLECTION_VIEWS_V1})
    create(writer)
    add(writer, "First", body=f"{WORDS}. Quiet.\n")
    settled(writer)
    page, = (writer.root / "Knowledge Base/Records/Work/Items").glob("*.md")
    stale = page.read_text().replace("title: First", "title: Edited")
    change(writer, "Second", body="Quiet.\n")
    settled(writer)
    page.write_text(stale)
    passes(writer, 0.0, 10.0)
    assert holds(writer)
    clean(writer, remove(writer))
    reference, = writer.connection.execute("SELECT held_id FROM held_candidates").fetchone()
    with writer.read_snapshot():
        row, before = edit_back_row(writer, reference), writer._item(CID, KEY)
    with pytest.raises(collections.CollectionError, match="STALE_RECORD"):
        edit_back.resumed_update(writer, row, writer._collection(CID)[1], before)


def edit_back_row(writer, reference):
    return writer._held(CID, reference, corrections=True)


# --- imported collections ---------------------------------------------------------------------------------------


def test_an_imported_collection_loses_the_words_with_its_old_history(tmp_path, writer):
    _import_history(tmp_path, writer)
    settled(writer)
    kept, = (writer.root / record_history.history_root() / CID).glob("*/*.json")
    for words in ("prior body", "retained correction", "invented migration history"):
        assert places(writer, words)
        report = remove(writer, words)
        # The old log of the memory's files belongs to the cleaner of the activity log.
        assert [place for place in places(writer, words) if not place.endswith("log.md")] == []
        assert report.done and not report.staying
        cold(writer.connection)
    entry = json.loads(kept.read_text())
    assert entry["why"] == entry["prior"]["body"] == REMOVED and entry["prior"]["values"] == {"title": "First", "count": 1}
    manifest = writer._collection(CID)[1]
    assert entry["prior"]["payload_hash"] == records._payload_hash(manifest, KEY, entry["prior"]["values"], REMOVED)
    assert writer.inspect_collection(CID)["audit"]["status"] == "gap"


def test_an_untouched_imported_row_loses_the_words_in_its_original_and_its_page(tmp_path, writer):
    _import_history(tmp_path, writer)
    settled(writer)
    path, raw = legacy_originals.get(writer.connection, CID, "item", KEY)
    assert b"title: First" in raw
    report = remove(writer, "First")
    assert [place for place in places(writer, "First") if not place.endswith("log.md")] == []
    assert report.named(report.lost, LOST_ORIGINAL) == [f"collection {CID} imported original item:{KEY}"]
    assert f"title: {REMOVED}".encode() in legacy_originals.get(writer.connection, CID, "item", KEY)[1]
    assert REMOVED in (writer.root / path).read_text()


def test_words_that_only_the_file_of_an_imported_row_holds_leave_its_original_and_its_page(tmp_path, writer):
    root, path = _items(tmp_path, values={"title": "First"})
    page = path.parent / "Items/Original.md"
    page.write_text(page.read_text().replace("---\n", f"---\n# {WORDS}\n", 1))
    with _capture(tmp_path, root, path) as (audit, captured), writer.connection:
        writer.connection.execute("BEGIN")
        legacy_import.import_legacy_collection(writer.connection, captured, audit=audit, context=CONTEXT)
    assert WORDS in page.read_text() and WORDS not in held(writer.connection)
    clean(writer, remove(writer))
    assert "First" in page.read_text() and writer._item(CID, KEY)["row_version"] == 1
    cold(writer.connection)


# --- files beside the store -------------------------------------------------------------------------------------


def archived(writer):
    create(writer)
    add(writer, f"{WORDS} at noon", body=f"{WORDS}. Quiet.\n")
    settled(writer)
    page, = (writer.root / "Knowledge Base/Records/Work/Items").glob("*.md")
    rel = page.relative_to(writer.root).as_posix()
    conversion._archive(writer.root, CID, {"txn_id": 7, "files": {rel: hashlib.sha256(page.read_bytes()).hexdigest()}})
    return conversion.archive_folder(writer.root, CID, 7), rel


def test_an_archived_row_file_loses_the_words_and_still_verifies(writer):
    folder, rel = archived(writer)
    assert any(".collection-archive" in place for place in places(writer))
    report = remove(writer)
    clean(writer, report)
    assert report.counts["archived row files cut"] == 1
    assert list(conversion._verified(folder)[0]) == [rel] and "Quiet." in (folder / "files" / rel).read_text()


def test_the_archive_of_an_unfinished_conversion_waits(writer):
    folder, _rel = archived(writer)
    with writer._mutation():
        conversion.put(writer._execute, CID, {"phase": conversion.COMMITTED, "txn_id": 7, "files": {}})
    marks, progress = every(writer, CID, WORDS), Progress()
    report = remove(writer, marks=marks, progress=progress)
    assert not report.done and WAITS_CONVERSION in json.dumps(report.as_dict())
    assert all(".collection-archive" in place for place in places(writer)) and conversion._verified(folder)
    with writer._mutation():
        conversion.put(writer._execute, CID, None)
    clean(writer, remove(writer, marks=marks, progress=progress))


def log_manifest():
    return manifest_text(layout="markdown-log").replace("  item: {level: 3, key: record_id}", (
        "  item_heading: {level: 3, fields: [{name: title, type: string}], separator: ' · '}\n"
        "  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}\n"
        "  insertion: newest-first")).replace("    count: {type: integer}", "    details: {type: array, items: {type: object}}")


def test_the_text_around_the_rows_of_a_log_loses_the_words(writer):
    text = log_manifest()
    writer.create_collection(manifest_path(), text, why="capture", scaffold=False)
    writer.append_record(CID, item={"title": f"{WORDS} at noon", "details": []}, item_key=KEY, why="capture")
    settled(writer)
    page = writer.root / "Knowledge Base/Records/Work/Log.md"
    frame = json.loads(log_view.load(None, writer._collection(CID)[1]).as_json())
    frame["text"] = frame["text"].replace("## Entries", f"{WORDS} here. Quiet.\n\n## Entries")
    writer.replace_log_frame(CID, json.dumps(frame), why="intro", request_id="intro")
    settled(writer)
    assert f"{WORDS} here" in page.read_text()
    report = remove(writer)
    clean(writer, report)
    assert report.counts["log texts cut"] == 1 and "Quiet." in page.read_text()
    cold(writer.connection)


# --- what stays, and what a reader sees -------------------------------------------------------------------------


def test_names_by_which_rows_are_read_stay_and_are_named(writer):
    text = manifest_text().replace("count: {type: integer}", "count: {type: integer}\n    mira: {type: enum, enum: [Mira swims, other]}").replace(
        "storage:\n", "item_filename:\n  version: 1\n  fields: [title]\nstorage:\n")
    writer.create_collection("Knowledge Base/Records/Mira swims/_collection.md", text, why="capture", scaffold=False)
    writer.append_record(CID, item={"title": f"{WORDS} at noon"}, item_key=KEY, why="capture")
    settled(writer)
    report = remove(writer)
    assert report.named(report.staying, KEPT_DECLARED) == [f"collection {CID} field mira"]
    assert report.named(report.staying, KEPT_FOLDER_ROWS) == [f"collection {CID} folder"]
    assert len(report.named(report.staying, KEPT_FILE)) == 1
    assert WORDS not in json.dumps(report.as_dict())
    cold(writer.connection)


def test_letters_inside_a_longer_word_are_named_as_letters(writer):
    create(writer)
    add(writer, "Unexplored", body="Ore melts.\n")
    report = remove(writer, "Ore", marks=[StoreMark(RowValue(KEY, 1, 1), "Ore", "", " melts.\n")])
    assert report.named(report.staying, KEPT_LETTERS) == [f"collection {CID} row {KEY}"]
    assert not report.named(report.staying, KEPT_UNMARKED)


def test_the_audit_and_the_history_page_show_a_removal(writer):
    lived_in(writer)
    assert "removed" not in writer.inspect_collection(CID)["audit"]
    remove(writer)
    events, descriptions = named(writer.connection)
    audit = writer.inspect_collection(CID)["audit"]
    assert audit == {"status": "ok", "gaps": [], "removed": {"events": len(events), "descriptions": len(descriptions)}}
    assert events and descriptions
    page = (writer.root / history.main_path(writer._projection_manifest(CID))).read_text()
    assert f"Events cut: {len(events)}. Descriptions cut: {len(descriptions)}." in page and WORDS not in page


def test_the_compacted_file_and_its_copy_hold_the_same_history(writer):
    lived_in(writer)
    remove(writer)
    with closing(sqlite3.connect(replica.replica_path(writer.root))) as copy:
        cold(copy)
        assert WORDS not in held(copy)
    assert not writer.handle.path.with_name(writer.handle.path.name + "-wal").stat().st_size or places(writer) == []


@pytest.mark.parametrize("profile,command", [
    ("records", commands.op_record_memory), ("planning", plan_memory.plan_memory)])
def test_the_command_that_inspects_a_collection_says_what_stands_on_a_removal(writer, profile, command):
    lived_in(writer, "json", profile)
    remove(writer)
    events, descriptions = named(writer.connection)
    with preview_store(writer.root, writer.handle), request_scope(owner_principal(surface="mcp")):
        shown = command(writer.root, action="inspect", collection=manifest_path(profile))
    assert shown["audit"]["removed"] == {"events": len(events), "descriptions": len(descriptions)}
    assert shown["audit"]["status"] == "ok" and WORDS not in json.dumps(shown, default=str)


def test_no_other_count_passes_for_a_removal():
    audit = {"status": "ok", "gaps": [], "removed": {"events": 1, "descriptions": 0}}
    assert planning._valid_inspection_audit(audit)
    for wrong in ({"events": 1}, {"events": "1", "descriptions": 0}, {"events": True, "descriptions": 0},
                  {"events": -1, "descriptions": 0}, {"events": 1, "descriptions": 0, "words": 1}, None):
        assert not planning._valid_inspection_audit({**audit, "removed": wrong})
        assert not record_governance.valid_removed_counts(wrong)


def test_the_past_values_of_a_row_and_the_index_of_its_times_lose_the_words(writer):
    writer.create_collection("Knowledge Base/Records/Lamps/_collection.md", equipment_manifest(LAMPS, "Lamps"),
                             why="declare", scaffold=False)
    key = writer.append_record(LAMPS, item={"asset_tag": "L-17", "location": f"{WORDS} here"}, why="capture",
                               effective_at="2026-03-02")["item_key"]
    for location, at in (("Shelf B", "2026-03-05"), (f"{WORDS} there", "2026-03-03")):
        container, version = writer.current_guards(LAMPS, key)
        writer.update_record(LAMPS, item_key=key, changes={"location": location}, expected_container_hash=container,
                             expected_item_version=version, why="move", effective_at=at)
    timeline_index.request(writer.handle.path, LAMPS, "location")
    writer.seed_timeline_indexes()
    while timeline_index.due(writer.connection, LAMPS):
        writer.backfill_derived(LAMPS, limit=10, projection=False, rollup=False, references=False)
    settled(writer)
    spans = "SELECT * FROM field_spans ORDER BY 1,2,3,4"
    before = writer.connection.execute(spans).fetchall()
    assert WORDS in repr(before)
    report = store.remove(writer, LAMPS, every(writer, LAMPS, WORDS), Wordings((WORDS,)), progress=Progress(),
                          authority_check=lambda: True)
    clean(writer, report)
    assert report.counts["earlier values cut"] == 1
    after = writer.connection.execute(spans).fetchall()
    assert len(after) == len(before) and "here" in repr(after) and "there" in repr(after)
    cold(writer.connection, LAMPS)


def test_a_derived_collection_keeps_its_rows_and_loses_the_words_in_its_description(writer):
    writer.create_collection(PATH, TEXT.replace("title: Samples", f"title: {WORDS}"), why=WORDS, scaffold=False)
    settled(writer)
    marks = [*every(writer, DERIVED, WORDS), StoreMark(RowValue(KEY, 1, 1), WORDS)]
    report = store.remove(writer, DERIVED, marks, Wordings((WORDS,)), progress=Progress(), authority_check=lambda: True)
    assert report.named(report.staying, KEPT_DERIVED) == [f"collection {DERIVED}"] and len(report.staying) == 1
    assert places(writer) == []
    cold(writer.connection, DERIVED)


def test_a_type_declaration_with_the_words_is_named(writer):
    create(writer)
    add(writer, f"{WORDS} at noon")
    name, version = writer.connection.execute("SELECT type_name,type_version FROM collections").fetchone()
    declaration = json.loads(writer.connection.execute(
        "SELECT declaration_json FROM collection_type_versions WHERE name=? AND version=?", (name, version)).fetchone()[0])
    word = declaration["name"]
    report = remove(writer, word, marks=[])
    assert len(report.named(report.staying, KEPT_TYPE)) == 1


def test_an_imported_log_loses_the_words_in_its_original(tmp_path, writer):
    text = log_manifest()
    path = writer.root / manifest_path()
    path.parent.mkdir(parents=True)
    path.write_text(text)
    manifest = collections.load_manifest(writer.root, path)
    row = log_view.render_block(manifest, {"item_key": KEY, "values": {"title": f"{WORDS} at noon", "details": []}}, "\n")
    (path.parent / "Log.md").write_text(f"{WORDS} here. Quiet.\n\n## Entries\n\n{row}\n")
    with _capture(tmp_path, writer.root, path) as (audit, captured), writer.connection:
        writer.connection.execute("BEGIN")
        legacy_import.import_legacy_collection(writer.connection, captured, audit=audit, context=CONTEXT)
    assert WORDS.encode() in legacy_originals.get(writer.connection, CID, "log", "source")[1]
    report = remove(writer)
    clean(writer, report)
    assert b"Quiet." in legacy_originals.get(writer.connection, CID, "log", "source")[1]
    assert report.named(report.lost, LOST_ORIGINAL) == [f"collection {CID} imported original log:source"]
    cold(writer.connection)
