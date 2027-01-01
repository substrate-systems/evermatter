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
    TIDES,
    at_rest,
    fresh,
    holds,
    kept_history,
    number,
    opened,
    put,
    put_file,
    put_in_trash,
    scan_page,
    settled,
    stored,
)
from test_cell_remove import OPERATOR, request_for
from test_cell_remove import OWNER as RECIPIENT
from test_cell_remove_set import bound as filed
from test_cell_remove_set import kinds
from test_collection_store_writer import CID
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import OWNER, note
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_scope_sets import commit

from evermatter import (
    cell_remove,
    cell_remove_carry,
    cell_remove_goes,
    cell_remove_local,
    cell_remove_places,
    cell_remove_set,
    compiled_history,
    memory_refs,
    write_intake,
)
from evermatter.cell_remove import Block
from evermatter.cell_remove_carry import Folders, Place
from evermatter.cell_remove_places import CitationForm, Findings, PlaceKind
from evermatter.cell_remove_request import read_note
from evermatter.cell_remove_set import Kind
from evermatter.collection_store import connection, derived_rows, replica
from evermatter.governance import store as governance_store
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

    later = "Knowledge Base/Notes/Later Quote.md"
    with opened(vault) as bound:
        commit(bound, {later: note(f"title: Later Quote\ntype: note\nexomem_id: {number(7)}\n", f"Later: {QUOTE}.\n")})
        settled(vault, bound)
    after = find(at_rest(vault), number(1))
    assert every_line(in_store) < every_line(after), "each answer still fits its line"
    (new,) = every_line(after) - every_line(in_store)
    assert [line.shown.places[0].path for line in after.lines if line.id == new[0]] == [later]


def test_each_kind_of_item_is_the_same_set_in_each_mode(vault):  # noqa: F811
    """Defect: a store cell leaves a part, a frame, a member or a copied transcript behind, or takes shared comments."""
    folders = Folders(vault=vault, state=vault)
    put(folders, "Sources/Tide Book.md", 1, filed(folders, "Sources/tide-book.pdf", b"%PDF tide book"), WORDS)
    put(folders, "Sources/.Tide Book.parts/part-02.md", 2, 'part_of: "[[Knowledge Base/Sources/Tide Book]]"\n', WORDS)
    put(folders, "Sources/Harbour Film.md", 3, filed(folders, "Sources/harbour.mp4", b"film"), WORDS)
    put(folders, "Sources/Harbour Film frame 1.md", 4, filed(folders, "Sources/frame-1.png", b"picture")
        + 'parent_media: "[[Knowledge Base/Sources/Harbour Film]]"\n')
    put(folders, "Sources/Signed Papers.md", 5, filed(folders, "Sources/papers.asice", b"container"))
    put(folders, "Sources/Signed Paper One.md", 6,
        'container_member:\n  parent_page: "[[Knowledge Base/Sources/Signed Papers]]"\n  name: one.pdf\n'
        + filed(folders, "Sources/one.pdf", b"paper one"), WORDS)
    put(folders, "Sources/Lamp Transcript.md", 7, "", WORDS)
    recording = put(folders, "Sources/Lamp Recording.md", 8, filed(folders, "Sources/lamp.m4a", b"sound")
                    + 'text_from: "[[Knowledge Base/Sources/Lamp Transcript]]"\n',
                    f"My own line about the lamp.\n\n## Extracted text\n\n{WORDS}")
    comments = put(folders, "Sources/Film Comments.md", 9, "", WORDS)
    for at, name in ((10, "Film One"), (11, "Film Two")):
        put(folders, f"Sources/{name}.md", at, 'discussion: "[[Knowledge Base/Sources/Film Comments]]"\n')
    build_indexes(vault)

    def sets() -> dict[int, tuple]:
        found = {at: cell_remove_set.resolve(at_rest(vault), number(at)) for at in (1, 3, 5, 7, 10)}
        return {at: (each.digest, kinds(each), dict(each.cleared), dict(each.shared)) for at, each in found.items()}

    in_files = sets()
    assert [len(in_files[at][1]) for at in (1, 3, 5)] == [3, 4, 4]
    assert set(in_files[7][2]) == {recording} and set(in_files[10][3]) == {comments}
    assert migrate_apply(vault) == 0
    with opened(vault) as bound:
        settled(vault, bound)
    assert sets() == in_files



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


def test_state_that_only_refers_to_the_item_is_listed_and_state_with_its_words_cannot_go(cell):
    """Defect: a receipt that keeps another Source out of every reply is removed, or the owner never hears that a version,
    a receipt or a grant keeps the name of the item."""
    version, *_ = kept_history(cell.root, TIDES, note("title: Tide Table\ntype: note\n", "High water.\n").decode(),
                               ["It follows [[Sources/Clinic Scan]]."])
    entry = {"version": 1, "old_ref": memory_refs.memory_ref(number(6)), "expected_hash": "0" * 64,
             "timestamp": "2026-01-03T00:00:00+00:00"}
    refers = put_file(cell.folders, "_Sources/corrections/one.json", json.dumps(
        {**entry, "new_ref": memory_refs.memory_ref(SCAN_ID), "new_path": SCAN, "reason": "A better copy."}))
    quotes = put_file(cell.folders, "_Sources/corrections/two.json", json.dumps(
        {**entry, "new_ref": memory_refs.memory_ref(number(8)), "new_path": "Knowledge Base/Sources/Other.md",
         "reason": f"It says: {PHRASE} It heals. See it."}))
    with closing(governance_store.open_connection(cell.root)) as grants, grants:
        grants.execute("UPDATE governance_session_grants SET paths = ?", (json.dumps([SCAN]),))

    folders = at_rest(cell.root)
    found = find(folders, SCAN_ID)
    named = {mention.place for mention in found.mentions}
    assert {version, refers} <= {place.path for place in named}
    assert "governance_session_grants" in {place.table for place in named}
    (words,) = [each for each in found.occurrences() if each.places[0].path == quotes]
    assert words.kind is PlaceKind.OTHER_STATE and not words.can_go
    with pytest.raises(ValueError, match="cannot go"):
        cell_remove_goes.settle(folders, found, CODE, [words.id])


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


def _imported(root: Path, collection: str, job: str, item: str, digest: str) -> None:
    """The rows by which the store says that `collection` imported this file: one job with one member."""
    with closing(sqlite3.connect(connection.store_path(root))) as conn, conn:
        conn.execute(
            "INSERT INTO import_jobs(job_id, identity, collection_id, binding_json, state, checkpoint_json, "
            "progress_json, window_started, window_expires, created_at, updated_at) VALUES (?, ?, ?, ?, 'complete', "
            "'{}', '{}', 1, 2, '2026-01-02', '2026-01-02')",
            (job, job, collection, json.dumps({"source": {"ref": memory_refs.memory_ref(item), "sha256": digest}})))
        conn.execute(
            "INSERT INTO import_members(collection_id, seq, txn_id, job_id, member_index, member_sha256, "
            "manifest_sha256, mapping_sha256, accepted, rejected, rows_digest, row_count_after, importer_version) "
            "SELECT ?, 1 + (SELECT count(*) FROM import_members WHERE collection_id = ?), min(txn_id), ?, 0, 'a', 'b', 'c', "
            "1, 0, 'd', 1, '1' FROM txns", (collection, collection, job))


def _total_and_summary(folders: Folders, collection: str) -> str:
    """One kept total of the collection and its summary page, as the store records them. Return the path of the page."""
    page = put_file(folders, "Records/Samples/items/_summary.md", "# Samples: summary\n\n2 imported rows.\n")
    with closing(sqlite3.connect(folders.state / connection.STORE_FILENAME)) as conn, conn:
        total = conn.execute("INSERT INTO rollup_definitions(collection_id, name, state, definition_json) "
                             "VALUES (?, 'by month', 'ready', '{}')", (collection,)).lastrowid
        conn.execute("INSERT INTO rollup_buckets VALUES (?, '2026-01', '[]', '{\"sum\": 2}')", (total,))
        conn.execute("INSERT INTO projection_state(path, collection_id, kind, published_row_version, published_sha256, "
                     "state) VALUES (?, ?, 'summary', 1, ?, 'current')", (page, collection, "0" * 64))
    return page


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
    # Two files went into the derived collection, and only the first of them is the item.
    digests = [hashlib.sha256(each).hexdigest() for each in (b"the item", b"the other file")]
    _imported(cell.root, derived, "job-1", SCAN_ID, digests[0])
    _imported(cell.root, CID, "job-2", SCAN_ID, "0" * 64)
    _imported(cell.root, derived, "job-3", number(9), digests[1])
    summary = _total_and_summary(cell.folders, derived)
    assert replica.replica_path(cell.root).is_file()
    tables = {each: f"{derived_rows.tables_prefix(each)}rows" for each in (derived, other)}
    with closing(sqlite3.connect(cell.folders.state / derived_rows.FILENAME)) as conn, conn:
        for table in tables.values():
            conn.execute(f"CREATE TABLE {table}(row_id INTEGER PRIMARY KEY, title TEXT)")
            conn.execute(f"INSERT INTO {table}(title) VALUES (?), ('another row')", (f"{PHRASE} It heals. See it.",))

    folders = at_rest(cell.root)
    found = find(folders, SCAN_ID)
    lines = {each.collection_id: each for each in found.collections}
    assert {name: (each.can_empty, each.imports) for name, each in lines.items()} == {derived: (True, 2), CID: (False, 1)}
    assert {place.table for each in found.occurrences() for place in each.places} == {tables[other]}
    with pytest.raises(ValueError, match="cannot go"):
        cell_remove_goes.settle(folders, found, CODE, [lines[CID].id])

    def answer(words: str) -> tuple:
        said = read_note(f"Item: {memory_refs.memory_ref(SCAN_ID)}\nRecipient: {RECIPIENT}\n"
                         f"{lines[derived].id[:cell_remove_places.SHORT_ID]}: {words}", [OPERATOR])
        asked, blocks, _old = cell_remove._answers(found, said, request_for(), CODE)
        return blocks, cell_remove._goes(asked, found)

    page = Place(Tree.VAULT, "Knowledge Base/Records/Samples/collection.md")
    assert answer("it may stay") == ({Block.COLLECTION_HOLDS_ITEM: (page,)}, frozenset())
    assert answer("it goes") == ({}, {lines[derived].id})

    target = fresh(tmp_path)
    done = cell_remove_goes.settle(folders, found, CODE, [lines[derived].id])
    plain = {each.id for each in cell_remove_goes.settle(folders, found, CODE).goes}
    assert not done.blockers and {each.id for each in done.goes} - plain == {lines[derived].id}, "so a new wait begins"
    cell_remove_carry.carry(folders, target, done.removal, KEY)
    with closing(sqlite3.connect(target.state / derived_rows.FILENAME)) as conn:
        assert [conn.execute(f"SELECT count(*) FROM {tables[each]}").fetchone() for each in (derived, other)] == [(0,), (2,)]
    with closing(sqlite3.connect(target.state / connection.STORE_FILENAME)) as conn:
        assert conn.execute("SELECT job_id FROM import_jobs").fetchall() == [("job-2",)]
        assert conn.execute("SELECT job_id FROM import_members").fetchall() == [("job-2",)]
        assert conn.execute("SELECT count(*) FROM collections WHERE collection_id = ?", (derived,)).fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM rollup_buckets").fetchone() == (0,)
        assert conn.execute("SELECT state FROM projection_state WHERE path = ?", (summary,)).fetchone() == ("pending",)
    # No replica is left to take old rows over from, and no digest that would call the other file an old one.
    assert not (target.vault / summary).exists() and not replica.replica_path(target.vault).exists()
    assert not [file for digest in digests for folder in (target.vault, target.state) for file in holds(folder, digest)]

    # The run of the plan accepts this copy, and no total or summary of the collection is left to keep a value.
    record = cell_remove_local.recorded(folders, done.removal, KEY)
    assert cell_remove_local.prove(folders, target, done.removal, record).rows
