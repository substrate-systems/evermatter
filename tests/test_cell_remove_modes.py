"""A removal finds the same in a cell that keeps its pages in files and in one that keeps them in the store (OpenSpec
remove-item-from-cloud-cell, task 3), and what only the store has: record versions and held edits.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import _cell_remove
import pytest
from _cell_remove import (
    HARBOUR,
    KEY,
    PHRASE,
    SCAN,
    SCAN_ID,
    SUMMARY,
    at_rest,
    fresh,
    holds,
    number,
    opened,
    put,
    put_file,
    put_in_trash,
    scan_page,
    settled,
    stored,
)
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import OWNER
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import (
    cell_remove_carry,
    cell_remove_goes,
    cell_remove_local,
    cell_remove_places,
    cell_remove_set,
    compiled_history,
    memory_refs,
    write_intake,
)
from evermatter.cell_remove_carry import Folders, Place
from evermatter.cell_remove_places import CitationForm, Findings, PlaceKind
from evermatter.cell_remove_set import Kind
from evermatter.collection_store import connection, derived_rows
from evermatter.governance.principal import request_scope
from evermatter.state_families import Tree
from evermatter.vault_store import store_guard

#: The fixtures. An import would hide behind the arguments that carry their names.
cell, label = _cell_remove.cell, _cell_remove.label

CODE = bytes(range(16))
#: The key of a Records row.
SAID = "44444444-4444-4444-8444-444444444444"
WORDS = "Nine grey boats lay in the harbour before the evening tide turned to the north."
QUOTE = "the harbour before the evening tide turned to the north"


def find(folders: Folders, item: str) -> Findings:
    return cell_remove_places.find(folders, item, code=CODE)


def every_line(found: Findings) -> set[tuple]:
    """Each line with its places, by their ids."""
    return {(line.id, line.kind, tuple(each.id for each in line.members)) for line in found.lines}


def test_a_cell_gives_the_same_lines_and_groups_in_each_mode(vault):  # noqa: F811
    """Defect: a place that only one of the two modes shows, or an id that changes with the move to the store, so an
    answer of the owner is lost."""
    folders = Folders(vault=vault, state=vault)
    item = put(folders, "Sources/Clinic Letter.md", 1, "", WORDS)
    put(folders, "Sources/Another Letter.md", 2, "", WORDS)
    put(folders, "Sources/Third Letter.md", 3, "", f"> {QUOTE}")
    page = put(folders, "Notes/Harbour Notes.md", 4, "", f"He wrote that {QUOTE}.")
    put(folders, "Notes/Edited.md", 5, "", "The quote is gone.")
    for identity, name in ((4, page), (5, "Knowledge Base/Notes/Edited.md")):
        folder = compiled_history.history_dir(memory_refs.memory_ref(number(identity))).removeprefix("Knowledge Base/")
        put_file(folders, f"{folder}/20260102T000000000000Z-00000001.json", json.dumps({
            "version": compiled_history.ENTRY_VERSION, "path": name, "prior": {"source": f"Once: {QUOTE}."}}))
    put_in_trash(folders, "Reply.md", "Knowledge Base/Notes/Reply.md", 6, text=f"Reply to: {QUOTE}.")
    log = vault / "Knowledge Base/log.md"
    before = log.read_text(encoding="utf-8") if log.exists() else "# Log\n\n---\n"
    log.write_text(f"{before}\n## [2026-01-04] edit | Notes/Harbour Notes\n\n> Quoted {QUOTE}.\n", encoding="utf-8")
    with write_intake._write(vault, create=True) as held:
        held.execute(
            "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
            "next_attempt_at, error_code) VALUES ('held-1', 'create_note', ?, 'principal:owner', 'mcp', 'failed', 1.0, "
            "1.0, 1.0, 'WRITER_BUSY')", (json.dumps({"title": "Kept reply", "content": f"I quote: {QUOTE}"}),),
        )
    build_indexes(vault)
    in_files = find(at_rest(vault), number(1))
    assert {line.kind for line in in_files.lines} == {
        PlaceKind.PAGE, PlaceKind.HISTORY, PlaceKind.TRASH_COPY, PlaceKind.LISTING_ENTRY, PlaceKind.KEPT_SAVE}

    assert migrate_apply(vault) == 0
    with opened(vault) as bound:
        settled(vault, bound)
    in_store = find(at_rest(vault), number(1))

    assert stored(vault, "SELECT count(*) FROM store_pages WHERE path = ?", item) == [(1,)], "the pages are in the store now"
    assert in_store.item.digest == in_files.item.digest
    assert every_line(in_store) == every_line(in_files)


def test_a_record_version_is_a_place_that_cannot_go(cell, tmp_path):
    """Defect: the words of the item in a record are not shown, or an answer removes a version out of a history."""
    with opened(cell.root) as bound, request_scope(OWNER):
        bound.append_record(CID, item={"title": f"She said: {PHRASE} It heals. See it."}, item_key=SAID,
                            why="capture")
        settled(cell.root, bound)
    folders = at_rest(cell.root)
    found = find(folders, SCAN_ID)
    versions = [each for each in found.occurrences() if each.kind is PlaceKind.RECORD_VERSION]
    assert versions and not any(each.can_go for each in versions)
    assert any(SAID in each.title for each in versions)
    with pytest.raises(ValueError, match="cannot go"):
        cell_remove_goes.settle(folders, found, CODE, [versions[0].id])
    assert not found.blockers
    cell_remove_carry.carry(folders, fresh(tmp_path), cell_remove_goes.settle(folders, found, CODE).removal, KEY)


def test_what_refers_to_the_item_is_named_and_what_cites_it_blocks(cell):
    """Defect: a record that names the removed item is not on the list of the places that keep its name, or a page that
    the owner could edit keeps a source that leads nowhere."""
    found = find(cell.folders, SCAN_ID)
    named = {mention.place.table for mention in found.mentions}
    assert any(store_guard.holds_records(table) for table in named), "the Records row cites the item"
    assert (SUMMARY, CitationForm.FIELD) in {(each.page, each.form) for each in found.citations}
    assert HARBOUR not in {each.place.path for each in found.mentions}, "it shares the original, and never names the item"
    assert set(found.item.shared.values()) == {(HARBOUR,)}


def _hold(root: Path, path: str, body: bytes, *, in_row: bool = True) -> None:
    """An outside edit that the store set aside, as `projector` writes it: in the file, and in the row unless it is large."""
    (root / path).write_bytes(body)
    with closing(sqlite3.connect(connection.store_path(root))) as conn, conn:
        conn.execute(
            "INSERT INTO store_held(path, kind, base_revision, store_revision, sha256, body, detected_at) "
            "VALUES (?, 'edit', 1, 1, ?, ?, '2026-01-06T10:00:00+00:00')",
            (path, hashlib.sha256(body).hexdigest(), body if in_row else None))


@pytest.mark.parametrize("in_row", [True, False], ids=["in the store", "in the file alone"])
def test_a_held_edit_of_another_page_is_a_place_and_goes_from_the_file_too(cell, tmp_path, in_row):
    """Defect: an edit that the store set aside is found nowhere, or its words stay in the file of the page."""
    body = scan_page("", "Harbour Scan", number(9), f"{PHRASE} It heals. See it.")
    _hold(cell.root, HARBOUR, body, in_row=in_row)
    folders = at_rest(cell.root)
    found = find(folders, SCAN_ID)
    (each,) = [each for each in found.occurrences() if each.kind is PlaceKind.HELD_EDIT]
    assert each.goes and each.goes[0].table == "store_held" and each.restores == HARBOUR

    target = fresh(tmp_path)
    done = cell_remove_goes.settle(folders, found, CODE, [each.id])
    assert not done.blockers and each.id in {going.id for going in done.goes}
    cell_remove_carry.carry(folders, target, done.removal, KEY)
    assert holds(target.vault, PHRASE) == [] and holds(target.state, PHRASE) == []
    assert b"The harbour at low water." in (target.vault / HARBOUR).read_bytes()


def test_a_held_edit_of_the_item_belongs_to_it(cell):
    """Defect: the edit from outside stays in the store when its page goes."""
    _hold(cell.root, SCAN, scan_page("", text="Another wording."))
    found = find(at_rest(cell.root), SCAN_ID)
    (member,) = [each for each in found.item.members if each.kind is Kind.HELD_EDIT]
    assert member.place.table == "store_held" and member.of == SCAN
    assert member.place in cell_remove_goes.removal(cell.folders, found).going


def test_a_held_edit_of_another_page_at_the_path_of_the_item_refuses(cell):
    """Defect: an edit of another page goes unseen, because it was made at the path of the item."""
    _hold(cell.root, SCAN, scan_page("", identity=number(9), text="A page of its own."))
    with pytest.raises(cell_remove_set.PlanRefused) as stopped:
        find(at_rest(cell.root), SCAN_ID)
    assert set(stopped.value.refusals) == {cell_remove_set.Refusal.HELD_EDIT_OF_ANOTHER}


def test_the_item_goes_from_a_store_cell_by_what_the_plan_found(cell, tmp_path):
    """Defect: the set of the plan does not fit the carry, so a cell with real state cannot run or keeps the text."""
    found = find(cell.folders, SCAN_ID)
    done = cell_remove_goes.settle(cell.folders, found, CODE)
    assert not done.blockers
    target = fresh(tmp_path)
    did = cell_remove_carry.carry(cell.folders, target, done.removal, KEY)
    assert Place(Tree.VAULT, SCAN) in did.gone
    assert holds(target.vault, PHRASE) == [] and holds(target.state, PHRASE) == []
    assert {each.kind for each in done.goes} == {Kind.ITEM}


def _import_of_the_item(root: Path, collection: str, job: str) -> None:
    """The rows by which the store says that `collection` imported the item: one job with one member."""
    with closing(sqlite3.connect(connection.store_path(root))) as conn, conn:
        conn.execute(
            "INSERT INTO import_jobs(job_id, identity, collection_id, binding_json, state, checkpoint_json, "
            "progress_json, window_started, window_expires, created_at, updated_at) VALUES (?, ?, ?, ?, 'complete', "
            "'{}', '{}', 1, 2, '2026-01-02', '2026-01-02')",
            (job, job, collection, json.dumps({"source": {"ref": memory_refs.memory_ref(SCAN_ID), "sha256": "0" * 64}})))
        conn.execute(
            "INSERT INTO import_members(collection_id, seq, txn_id, job_id, member_index, member_sha256, "
            "manifest_sha256, mapping_sha256, accepted, rejected, rows_digest, row_count_after, importer_version) "
            "SELECT ?, 1, min(txn_id), ?, 0, 'a', 'b', 'c', 1, 0, 'd', 1, '1' FROM txns", (collection, job))


def test_a_collection_that_imported_the_item_is_one_line_and_gets_empty(cell, tmp_path):
    """Defect: the rows of an imported file ask one question each, or the answer leaves some of them behind, or the
    rows of another collection go too."""
    derived, other = "88888888-8888-4888-8888-888888888888", "99999999-9999-4999-8999-999999999999"
    with closing(sqlite3.connect(connection.store_path(cell.root))) as conn, conn:
        names = [name for _at, name, *_ in conn.execute("PRAGMA table_info(collections)")]
        made = {"collection_id": derived, "manifest_path": "Knowledge Base/Records/Samples/collection.md",
                "source_path": "Knowledge Base/Records/Samples/items", "derived": 1}
        row = dict(zip(names, conn.execute("SELECT * FROM collections WHERE collection_id = ?", (CID,)).fetchone(), strict=True))
        conn.execute(f"INSERT INTO collections({', '.join(names)}) VALUES ({', '.join('?' * len(names))})",
                     [{**row, **made}[name] for name in names])
    _import_of_the_item(cell.root, derived, "job-1")
    _import_of_the_item(cell.root, CID, "job-2")
    tables = {each: f"{derived_rows.tables_prefix(each)}rows" for each in (derived, other)}
    with closing(sqlite3.connect(cell.folders.state / derived_rows.FILENAME)) as conn, conn:
        for table in tables.values():
            conn.execute(f"CREATE TABLE {table}(row_id INTEGER PRIMARY KEY, title TEXT)")
            conn.execute(f"INSERT INTO {table}(title) VALUES (?), ('another row')", (f"{PHRASE} It heals. See it.",))

    folders = at_rest(cell.root)
    found = find(folders, SCAN_ID)
    lines = {each.collection_id: each for each in found.collections}
    assert {name: (each.can_empty, each.imports) for name, each in lines.items()} == {derived: (True, 1), CID: (False, 1)}
    assert {place.table for each in found.occurrences() for place in each.places} == {tables[other]}
    with pytest.raises(ValueError, match="cannot go"):
        cell_remove_goes.settle(folders, found, CODE, [lines[CID].id])

    target = fresh(tmp_path)
    done = cell_remove_goes.settle(folders, found, CODE, [lines[derived].id])
    assert not done.blockers and lines[derived].id in {each.id for each in done.goes}
    cell_remove_carry.carry(folders, target, done.removal, KEY)
    with closing(sqlite3.connect(target.state / derived_rows.FILENAME)) as conn:
        assert [conn.execute(f"SELECT count(*) FROM {tables[each]}").fetchone() for each in (derived, other)] == [(0,), (2,)]
    with closing(sqlite3.connect(target.state / connection.STORE_FILENAME)) as conn:
        assert conn.execute("SELECT job_id FROM import_jobs").fetchall() == [("job-2",)]
        assert conn.execute("SELECT job_id FROM import_members").fetchall() == [("job-2",)]
        assert conn.execute("SELECT count(*) FROM collections WHERE collection_id = ?", (derived,)).fetchone() == (1,)

    # The run of the plan accepts this copy, and no total or summary of the collection is left to keep a value.
    record = cell_remove_local.recorded(folders, done.removal, KEY)
    assert cell_remove_local.prove(folders, target, done.removal, record).rows
