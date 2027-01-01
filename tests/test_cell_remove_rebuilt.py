"""What a removal computes again from the state that stays (OpenSpec remove-item-from-cloud-cell, task 4).

A sum of faces, a count of saves or a summary page can keep a share of the item after its own rows are gone. So each test
compares the new state with one that is counted from what stays.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import replace

import numpy as np
import pytest
from _cell_remove import (  # noqa: F401 -- `vault` and `label` are fixtures that `cell` rests on.
    KEY,
    SCAN,
    SCAN_ID,
    at_rest,
    cell,
    fresh,
    label,
    put,
    put_file,
)
from test_cell_remove_places import CODE, find, folders  # noqa: F401 -- `folders` is a fixture.
from test_vault_store_migration import vault  # noqa: F401

from evermatter import (
    cell_remove_carry,
    cell_remove_goes,
    cell_remove_places,
    face_store,
    reserved_paths,
)
from evermatter.cell_remove_carry import Folders, Place, Removal
from evermatter.cell_remove_places import PlaceKind
from evermatter.state_families import Tree

INDEX, PEOPLE = reserved_paths.FACE_INDEX_PATH, reserved_paths.FACE_PEOPLE_PATH
PICTURE, OTHER = "Knowledge Base/Sources/letter.png", "Knowledge Base/Sources/other.png"
QUEUE = ".write-intake.sqlite"


def vector(*at: int) -> np.ndarray:
    made = np.zeros(512, dtype=np.float32)
    made[list(at)] = 1.0
    return made


@pytest.fixture
def pictured(folders) -> Folders:  # noqa: F811
    """The item files a picture with four faces. Two of their groups hold a face of another picture too."""
    put_file(folders, "Sources/letter.png", b"\x89PNG one")
    put_file(folders, "Sources/other.png", b"\x89PNG two")
    page = folders.vault / "Knowledge Base/Sources/Clinic Letter.md"
    page.write_text(page.read_text().replace("type: source\n", f"type: source\nfile: {PICTURE}\n"))
    put(folders, "Sources/Other.md", 31, f"file: {OTHER}\n", "Another picture.")
    (folders.state / INDEX).parent.mkdir(parents=True)
    with closing(sqlite3.connect(folders.state / INDEX)) as index, index:
        index.executescript(face_store._INDEX_SCHEMA)
        index.execute("INSERT INTO face_setting(id, enabled, consent_at, epoch, generation) VALUES (1, 1, 'then', 'e', 7)")
        for at, (path, group) in enumerate([(PICTURE, 1), (OTHER, 1), (PICTURE, 2), (PICTURE, 3), (OTHER, 4), (PICTURE, 4),
                                            (OTHER, 5)], 1):
            index.execute("INSERT INTO faces(id, page, x, y, width, height, score, model_id, vector, group_id) "
                          "VALUES (?, ?, 0, 0, 1, 1, 1, 'm', ?, ?)", (at, path, face_store.pack_vector(vector(at)), group))
        index.executemany("INSERT INTO scanned_pages VALUES (?, 'm', ?, NULL)", [(PICTURE, 4), (OTHER, 3)])
        index.executemany("INSERT INTO groups VALUES (?, 'm', ?, ?)", [
            (1, face_store.pack_vector(vector(1, 2)), 2), (2, face_store.pack_vector(vector(3)), 1),
            (5, face_store.pack_vector(vector(7)), 1)])
        index.execute("INSERT INTO exclusions VALUES (2, ?, NULL, 0, 0, 1, 1)", (OTHER,))
    with closing(sqlite3.connect(folders.state / PEOPLE)) as people, people:
        people.executescript(face_store._PEOPLE_SCHEMA)
        people.executemany("INSERT INTO people VALUES (?, ?, ?)", [(1, "Ann", "ann"), (2, "Ben", "ben")])
        people.executemany("INSERT INTO groups VALUES (?, 'm', ?, ?)", [
            (3, face_store.pack_vector(vector(4)), 1), (4, face_store.pack_vector(vector(5, 6)), 2)])
        people.executemany("INSERT INTO group_people VALUES (?, ?)", [(3, 1), (4, 2)])
    return folders


def test_a_group_of_faces_keeps_no_share_of_a_face_that_goes(pictured, tmp_path):
    """Defect: the sum of a group still holds the removed face, or a name or the consent goes with its last face."""
    found = find(pictured)
    target = fresh(tmp_path)
    cell_remove_carry.carry(pictured, target, cell_remove_goes.settle(pictured, found, CODE).removal, KEY)

    with closing(sqlite3.connect(target.state / INDEX)) as index:
        assert index.execute("SELECT id, page, group_id FROM faces ORDER BY id").fetchall() == [
            (2, OTHER, 1), (5, OTHER, 4), (7, OTHER, 5)]
        groups = {at: (list(np.flatnonzero(face_store.unpack_vector(total))), count) for at, total, count in index.execute(
            "SELECT id, centroid_sum, face_count FROM groups")}
        assert groups == {1: ([2], 1), 5: ([7], 1)}
        assert index.execute("SELECT count(*) FROM exclusions").fetchone() == (0,)
        assert index.execute("SELECT enabled, consent_at, generation FROM face_setting").fetchone() == (1, "then", 8)
    with closing(sqlite3.connect(target.state / PEOPLE)) as people:
        groups = {at: (list(np.flatnonzero(face_store.unpack_vector(total))), count) for at, total, count in people.execute(
            "SELECT id, centroid_sum, face_count FROM groups")}
        assert groups == {3: ([], 0), 4: ([5], 1)}
        assert people.execute("SELECT display_name FROM people ORDER BY id").fetchall() == [("Ann",), ("Ben",)]
    for name in (INDEX, PEOPLE):
        raw = (target.state / name).read_bytes()
        for at in (1, 3, 4, 6):
            assert face_store.pack_vector(vector(at)) not in raw and face_store.pack_vector(vector(at, 2)) not in raw


def test_an_account_without_a_face_of_the_item_keeps_its_groups(pictured, tmp_path):
    with closing(sqlite3.connect(pictured.state / INDEX)) as index, index:
        index.execute("DELETE FROM faces WHERE page = ?", (PICTURE,))
        before = index.execute("SELECT * FROM groups ORDER BY id").fetchall()
    target = fresh(tmp_path)
    cell_remove_carry.carry(pictured, target, cell_remove_goes.settle(pictured, find(pictured), CODE).removal, KEY)
    with closing(sqlite3.connect(target.state / INDEX)) as index:
        assert index.execute("SELECT * FROM groups ORDER BY id").fetchall() == before


def _counts(folder: Folders) -> dict[str, list[tuple]]:  # noqa: F811
    """Each count of saves as the store keeps it, and as its rows give it."""
    with closing(sqlite3.connect(folder.state / QUEUE)) as conn:
        return {
            "kept": conn.execute("SELECT scope, state, n FROM intake_receipt_counts WHERE n ORDER BY 1, 2").fetchall(),
            "true": conn.execute("SELECT receipt_scope, state, count(*) FROM intake_scoped_receipts GROUP BY 1, 2 "
                                 "ORDER BY 1, 2").fetchall(),
        }


def test_the_counts_of_saves_follow_a_save_that_goes(cell, tmp_path):  # noqa: F811
    """Defect: the service says that a refused save still waits, or a cap counts bytes that are gone."""
    with closing(sqlite3.connect(cell.folders.state / QUEUE)) as conn, conn:
        for at, text in enumerate(("The scan shows a sprained ankle. It heals. See it.", "Count the boats."), 90):
            conn.execute(
                "INSERT INTO intake (id, command, arguments, principal, surface, state, accepted_at, updated_at, "
                "next_attempt_at, error_code) VALUES (?, 'create_note', ?, 'principal:owner', 'mcp', 'failed', 1.0, 1.0, "
                "1.0, 'REFUSED')", (f"kept-{at}", json.dumps({"title": "A reply", "content": text})))
    source = at_rest(cell.root)
    assert _counts(source)["kept"] == _counts(source)["true"], "the store must count right before"
    found = cell_remove_places.find(source, SCAN_ID, code=CODE)
    line = next(each for each in found.occurrences() if each.kind is PlaceKind.KEPT_SAVE)
    target = fresh(tmp_path)
    cell_remove_carry.carry(source, target, cell_remove_goes.settle(source, found, CODE, [line.id]).removal, KEY)
    after = _counts(target)
    assert after["kept"] == after["true"] and after["true"] != _counts(source)["true"]


def test_a_row_with_new_values_must_be_a_row_that_stays(cell):  # noqa: F811
    """Defect: a value for a row that is not there is dropped without a word."""
    nowhere = Place(Tree.STATE, QUEUE, "intake", "[999]")
    removal = replace(Removal(pages=frozenset({SCAN}), identities=frozenset({SCAN_ID})), rows={nowhere: {"state": "x"}})
    assert cell_remove_carry.examine(cell.folders, removal).blockers[cell_remove_carry.Code.NOT_FOUND] == [nowhere]
