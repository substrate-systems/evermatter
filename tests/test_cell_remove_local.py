"""The clean copy of a cell and its two proofs (OpenSpec remove-item-from-cloud-cell, task 4).

The proof is tested by damage: each way in which a copy can be wrong must stop the run, and a stopped run must leave the
old state as it was and no word of the account on its scratch volume.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from _cell_remove import (  # noqa: F401 -- fixtures
    KEY,
    SCAN,
    SCAN_ID,
    cell,
    fresh,
    label,
    number,
    opened,
    put,
    put_file,
    settled,
)
from test_cell_remove import (  # noqa: F401 -- `folders` is a fixture
    WORDS,
    approve,
    ask,
    folders,
    settled_plan,
)
from test_cell_remove_carry import put_in_place
from test_cell_remove_modes import find as find_in_store
from test_cell_remove_places import CODE, find
from test_cell_remove_rebuilt import INDEX, pictured  # noqa: F401 -- `pictured` is a fixture
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, vault  # noqa: F401

from evermatter import (
    cell_remove,
    cell_remove_carry,
    cell_remove_goes,
    cell_remove_local,
    state_migration,
    state_paths,
)
from evermatter.cell_remove import NotApproved
from evermatter.cell_remove_carry import Folders, Removal
from evermatter.cell_remove_local import Fault, NotProven, Proof
from evermatter.collection_store import connection

LETTER = "Knowledge Base/Sources/Clinic Letter.md"
NOTES = "Knowledge Base/Notes/Harbour Notes.md"


@pytest.fixture
def scratch(tmp_path) -> Path:
    made = tmp_path / "scratch"
    (made / "lost+found").mkdir(parents=True)
    return made


def on(scratch: Path) -> list[str]:
    return sorted(entry.name for entry in scratch.iterdir() if entry.name != "lost+found")


def every_byte(root: Path) -> dict[str, tuple[int, str]]:
    """Each file below `root` with its time and its content."""
    return {file.relative_to(root).as_posix(): (file.stat().st_mtime_ns, hashlib.sha256(file.read_bytes()).hexdigest())
            for file in root.rglob("*") if file.is_file()}


def proven(source: Folders, target: Folders, removal: Removal, scratch: Path) -> Proof:
    """The steps of `apply` after the plan, for a cell whose plan another test makes."""
    record = cell_remove_local.recorded(source, removal, KEY)
    cell_remove_carry.carry(source, target, removal, KEY)
    proof = cell_remove_local.prove(source, target, removal, record)
    cell_remove_local._keep(scratch, record)
    return proof


def faults_of(run) -> dict[Fault, set[str]]:
    with pytest.raises(NotProven) as stopped:
        run()
    return {fault: {place.path for place in places} for fault, places in stopped.value.faults.items()}


# ---------------------------------------------------------------------------------------------------------- a clean run


def test_an_approved_plan_gives_a_proven_copy_twice(folders, tmp_path, scratch):  # noqa: F811
    request = approve(settled_plan(folders))
    before, target = every_byte(folders.vault.parent), fresh(tmp_path)

    first = cell_remove_local.apply(folders, target, scratch, request)
    assert first.files == len(every_byte(target.vault)) and first.named
    assert every_byte(folders.vault.parent) == before, "the old state is the way back"
    assert not (target.vault / LETTER).exists() and (target.vault / NOTES).exists()
    assert on(scratch) == [cell_remove_local.RECORD]
    assert (scratch / cell_remove_local.RECORD).stat().st_mode & 0o077 == 0

    assert cell_remove_local.verify(target, scratch).files == first.files
    assert on(scratch) == [cell_remove_local.RECORD], "the check of the restored backup needs the record"


def test_a_recording_loses_the_copied_words_and_nothing_else(folders, tmp_path, scratch):  # noqa: F811
    """Defect: the run also changes another line of the recording, or keeps the removed words as an earlier version."""
    head = f"---\ntitle: Visit\ntype: source\nexomem_id: {number(61)}\n"
    body = "---\n\nMy own line.\n\n## Extracted text\n\n"
    recording = put_file(folders, "Sources/Visit.md",
                         f'{head}text_from: "[[Sources/Clinic Letter]]"\n{body}{WORDS}\n')
    target = fresh(tmp_path)
    proven(folders, target, cell_remove_goes.settle(folders, find(folders), CODE).removal, scratch)
    assert (target.vault / recording).read_text() == f"{head}{body}\n"
    assert set(every_byte(target.vault)) == set(every_byte(folders.vault)) - {LETTER}, "no version of any page is written"


def test_a_restore_of_the_clean_backup_must_be_the_proven_copy(folders, tmp_path, scratch):  # noqa: F811
    target = fresh(tmp_path)
    first = cell_remove_local.apply(folders, target, scratch, approve(settled_plan(folders)))
    assert cell_remove_local.restored(target, scratch) == first
    (target.vault / NOTES).unlink()
    assert list(faults_of(lambda: cell_remove_local.restored(target, scratch))) == [Fault.FILE_MISSING]
    # A backup from before the removal is the worst one to keep.
    assert Fault.ITEM_BACK in faults_of(lambda: cell_remove_local.restored(folders, scratch))


def test_another_plan_than_the_approved_one_writes_nothing(folders, tmp_path, scratch):  # noqa: F811
    request = approve(settled_plan(folders))
    put(folders, "Sources/Clinic Letter.md", 1, "", f"{WORDS} Another line.")
    target = fresh(tmp_path)
    with pytest.raises(NotApproved):
        cell_remove_local.apply(folders, target, scratch, request)
    assert not target.vault.exists() and on(scratch) == []


@pytest.mark.parametrize("stop", ["plan", "record", "carry", "prove", "keep"])
def test_a_run_that_stops_leaves_the_old_state_and_no_word_on_its_scratch(folders, tmp_path, scratch, stop):  # noqa: F811
    request, before = approve(settled_plan(folders)), every_byte(folders.vault.parent)

    def step(name: str) -> None:
        if name == stop:
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        cell_remove_local.apply(folders, fresh(tmp_path), scratch, request, step=step)
    assert on(scratch) == [] and every_byte(folders.vault.parent) == before


def test_a_second_proof_that_stops_keeps_the_record_alone(folders, tmp_path, scratch):  # noqa: F811
    target = fresh(tmp_path)
    cell_remove_local.apply(folders, target, scratch, approve(settled_plan(folders)))

    def step(name: str) -> None:
        if name == "prove":
            raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        cell_remove_local.verify(target, scratch, step=step)
    assert on(scratch) == [cell_remove_local.RECORD]


def test_a_used_scratch_and_a_missing_record_stop_the_run(folders, tmp_path, scratch):  # noqa: F811
    assert list(faults_of(lambda: cell_remove_local.verify(folders, scratch))) == [Fault.NO_RECORD]
    (scratch / "left").write_text("from another run")
    request = approve(settled_plan(folders))
    assert list(faults_of(lambda: cell_remove_local.apply(folders, fresh(tmp_path), scratch, request))) == [Fault.NOT_EMPTY]
    assert on(scratch) == ["left"], "a run clears only what it wrote"


# --------------------------------------------------------------------------------------------------------- a wrong copy


def _add(new: Folders) -> None:
    put(new, "Notes/Another.md", 77, "", "Hello.")


def _lose(new: Folders) -> None:
    (new.vault / NOTES).unlink()


def _change(new: Folders) -> None:
    file = new.vault / NOTES
    file.write_text(file.read_text() + "x")


def _open_to_all(new: Folders) -> None:
    (new.vault / NOTES).chmod(0o777)


def _bring_back(new: Folders) -> None:
    put(new, "Sources/Clinic Letter.md", 1, "", "Hello.")


def _quote(new: Folders) -> None:
    put_file(new, "left.bin", b"\x00\x01" + WORDS.encode() + b"\x00")


@pytest.mark.parametrize(("damage", "faults"), [
    (_add, {Fault.FILE_ADDED}), (_lose, {Fault.FILE_MISSING}), (_change, {Fault.FILE_CHANGED}),
    (_open_to_all, {Fault.FILE_CHANGED}), (_bring_back, {Fault.ITEM_BACK, Fault.NAMES_ITEM}),
    (_quote, {Fault.FILE_ADDED, Fault.NAMES_ITEM}),
])
def test_each_difference_of_a_file_stops_the_run(folders, tmp_path, scratch, monkeypatch, damage, faults):  # noqa: F811
    request, carry = approve(settled_plan(folders)), cell_remove_carry.carry

    def damaged(source, target, removal, key):
        did = carry(source, target, removal, key)
        (target.vault / LETTER).parent.mkdir(exist_ok=True)
        damage(target)
        return did

    monkeypatch.setattr(cell_remove_carry, "carry", damaged)
    found = faults_of(lambda: cell_remove_local.apply(folders, fresh(tmp_path), scratch, request))
    assert set(found) == faults and on(scratch) == []


def store_of(new: Folders) -> sqlite3.Connection:
    return sqlite3.connect(new.state / connection.STORE_FILENAME)


def _wrong_pair(new: Folders) -> None:
    """Two pages change places, so that every count and every sum of one column stays."""
    with closing(store_of(new)) as conn, conn:
        (one, first), (two, second) = conn.execute("SELECT path, sha256 FROM store_pages ORDER BY path LIMIT 2").fetchall()
        conn.execute("UPDATE store_pages SET sha256 = CASE path WHEN ? THEN ? ELSE ? END WHERE path IN (?, ?)",
                     (one, second, first, one, two))


def _wrong_manifest(new: Folders) -> None:
    with closing(store_of(new)) as conn, conn:
        conn.execute("UPDATE store_manifest SET sha256 = ? WHERE path = (SELECT min(path) FROM store_pages)", ("0" * 64,))


def _lost_row(new: Folders) -> None:
    with closing(store_of(new)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DELETE FROM prior_paths WHERE rowid = (SELECT min(rowid) FROM prior_paths)")


def _used_number(new: Folders) -> None:
    with closing(store_of(new)) as conn, conn:
        conn.execute("UPDATE sqlite_sequence SET seq = seq - 1 WHERE name = 'store_audit'")


@pytest.mark.parametrize(("damage", "fault"), [
    (_wrong_pair, Fault.JOIN_BROKEN), (_wrong_manifest, Fault.JOIN_BROKEN), (_lost_row, Fault.ROWS_DIFFER),
    (_used_number, Fault.ROWS_DIFFER),
])
def test_each_difference_of_the_store_stops_the_run(cell, tmp_path, damage, fault):  # noqa: F811
    removal = cell_remove_goes.settle(cell.folders, find_in_store(cell.folders, SCAN_ID), CODE).removal
    target = fresh(tmp_path)
    record = cell_remove_local.recorded(cell.folders, removal, KEY)
    cell_remove_carry.carry(cell.folders, target, removal, KEY)
    cell_remove_local.prove(cell.folders, target, removal, record)
    damage(target)
    assert fault in faults_of(lambda: cell_remove_local.prove(cell.folders, target, removal, record))


def test_a_save_of_the_core_that_holds_the_item_goes_whole_and_unasked(cell, tmp_path):  # noqa: F811
    """Defect: a journal gives the removed text back, or the next check of the saves reports one without its journal."""
    ours, held, other = ("0190000000" + end * 6 for end in "abc")
    journals, words = cell.folders.state / "save-core", (cell.folders.vault / SCAN).read_text()
    (journals / "held").mkdir(parents=True)
    for name, text in ((ours, words), (f"held/{held}", words), (other, "Another page.")):
        (journals / f"{name}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in (
            {"command": "edit", "args": {}}, {"page": "Knowledge Base/Notes/Any.md", "raw": text})))
    with closing(store_of(cell.folders)) as conn, conn:
        conn.executemany("INSERT INTO store_meta(key, value) VALUES (?, ?)", [
            (kind + token, value) for token in (ours, held, other)
            for kind, value in (("core.outcome.", "saved"), ("core.result.", '{"terminal": null, "intents": []}'))])
    found = find_in_store(cell.folders, SCAN_ID)
    target = fresh(tmp_path)
    cell_remove_carry.carry(cell.folders, target, cell_remove_goes.settle(cell.folders, found, CODE).removal, KEY)
    left = {path.relative_to(target.state).as_posix() for path in (target.state / "save-core").rglob("*.jsonl")}
    assert left == {f"save-core/{other}.jsonl"}
    with closing(store_of(target)) as conn:
        assert {key for (key,) in conn.execute("SELECT key FROM store_meta WHERE key GLOB 'core.*'")} == {
            f"core.outcome.{other}", f"core.result.{other}"}


def test_a_deleted_row_in_a_free_page_stops_the_run(cell, tmp_path):  # noqa: F811
    """Defect: no row names the item, so the copy counts as clean, while its bytes still hold the words."""
    removal = cell_remove_goes.settle(cell.folders, find_in_store(cell.folders, SCAN_ID), CODE).removal
    target = fresh(tmp_path)
    record = cell_remove_local.recorded(cell.folders, removal, KEY)
    cell_remove_carry.carry(cell.folders, target, removal, KEY)
    words = (cell.folders.vault / SCAN).read_text()
    with closing(store_of(target)) as conn:
        conn.execute("PRAGMA secure_delete = OFF")
        with conn:
            conn.execute("INSERT INTO store_meta(key, value) VALUES ('a_test', ?)", (f"A letter. {words}",))
        with conn:
            conn.execute("DELETE FROM store_meta WHERE key = 'a_test'")
    found = faults_of(lambda: cell_remove_local.prove(cell.folders, target, removal, record))
    assert found == {Fault.NAMES_ITEM: {connection.STORE_FILENAME}}


def test_a_face_or_a_sum_that_stayed_stops_the_run(pictured, tmp_path, scratch):  # noqa: F811
    removal = cell_remove_goes.settle(pictured, find(pictured), CODE).removal
    target = fresh(tmp_path)
    proven(pictured, target, removal, scratch)
    record = cell_remove_local.recorded(pictured, removal, KEY)
    with closing(sqlite3.connect(pictured.state / INDEX)) as old, closing(sqlite3.connect(target.state / INDEX)) as new, new:
        new.execute("UPDATE groups SET centroid_sum = ? WHERE id = 1",
                    old.execute("SELECT centroid_sum FROM groups WHERE id = 1").fetchone())
        new.execute("UPDATE faces SET vector = ? WHERE id = 7", old.execute("SELECT vector FROM faces WHERE id = 1").fetchone())
    found = faults_of(lambda: cell_remove_local.prove(pictured, target, removal, record))
    assert set(found) == {Fault.ROWS_DIFFER, Fault.FACE_LEFT, Fault.GROUP_DIFFERS}


# ------------------------------------------------------------------------------------------------- what the cell builds


@pytest.fixture
def started(cell, tmp_path, scratch) -> Folders:  # noqa: F811
    """A store cell that started on its clean copy and ended its first passes."""
    removal = cell_remove_goes.settle(cell.folders, find_in_store(cell.folders, SCAN_ID), CODE).removal
    target = fresh(tmp_path)
    proven(cell.folders, target, removal, scratch)
    put_in_place(cell.folders, target, tmp_path)
    with opened(cell.root) as bound:
        settled(cell.root, bound)
    return Folders(cell.root, state_paths.vault_state_dir(cell.root))


def test_what_the_cell_built_on_the_copy_is_proven_too(started, scratch):
    proof = cell_remove_local.verify(started, scratch)
    assert proof.rows and on(scratch) == [cell_remove_local.RECORD]


def test_a_cell_that_still_works_is_asked_to_end_first(started, scratch):
    with closing(sqlite3.connect(connection.store_path(started.vault))) as conn, conn:
        conn.execute("UPDATE projection_state SET state = 'pending' WHERE path = (SELECT min(path) FROM projection_state)")
    assert list(faults_of(lambda: cell_remove_local.verify(started, scratch))) == [Fault.WORK_WAITS]


def test_words_of_the_item_in_an_index_stop_the_opening(started, scratch, cell):  # noqa: F811
    """Defect: the cell opens while its search still returns the removed text."""
    words = "The scan shows a sprained ankle. It heals."
    index = started.state / ".claims.sqlite"
    with closing(sqlite3.connect(index)) as conn, conn:
        conn.execute("CREATE TABLE a_later_cache(body TEXT)")
        conn.execute("INSERT INTO a_later_cache VALUES (?)", (words,))
    found = faults_of(lambda: cell_remove_local.verify(started, scratch))
    assert found[Fault.NAMES_ITEM] == {index.relative_to(started.state).as_posix()}


def test_the_item_at_its_old_path_stops_the_opening(started, scratch):
    (started.vault / SCAN).write_text("Another text at the same path.")
    assert Fault.ITEM_BACK in faults_of(lambda: cell_remove_local.verify(started, scratch))


# ---------------------------------------------------------------------------------------------------------- the command


def test_the_command_runs_both_phases_and_logs_counts_alone(folders, tmp_path, scratch, monkeypatch, capsys):  # noqa: F811
    request, target = approve(settled_plan(folders)), fresh(tmp_path)
    monkeypatch.setattr(cell_remove, "TERMINATION_LOG", tmp_path / "termination")
    monkeypatch.setattr(cell_remove, "read_request", lambda _folder: request)

    def run(phase: str, of: Folders) -> tuple[int, dict]:
        monkeypatch.setattr(cell_remove, "cell_folders", lambda _data: of)
        status = cell_remove.main([phase, "--data", str(of.vault.parent), "--new-data", str(target.vault.parent),
                                   "--scratch", str(scratch)])
        said = capsys.readouterr().out
        assert "Clinic" not in said and "Harbour" not in said
        return status, json.loads(said)

    status, said = run("apply", folders)
    assert status == 0 and set(said) == {"files", "rows", "named"}
    assert run("verify", target)[0] == 0
    (target.vault / NOTES).unlink()
    assert run("verify", target) == (1, {"code": "NOT_PROVEN", "blocks": {"FILE_MISSING": 1}})
    shutil.rmtree(target.vault.parent)
    (scratch / cell_remove_local.RECORD).unlink()
    ask(folders)
    status, said = run("apply", folders)
    assert status == 1 and said["code"] == "NOT_APPROVED" and "OPEN_LINES" in said["blocks"]
    state_migration.reset_state_resolution_cache_for_tests()


def test_the_volume_of_a_cell_is_read_and_written_at_its_own_places(tmp_path, monkeypatch):
    """Defect: the copy lands under another key, and the cell starts with an empty state."""
    data, new = tmp_path / "data", tmp_path / "new"
    monkeypatch.setattr(cell_remove, "DATA", data)
    monkeypatch.setenv("HOME", str(data / "host"))
    monkeypatch.delenv(state_paths.ENV_STATE_ROOT, raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    (data / "vault/Knowledge Base").mkdir(parents=True)
    state_migration.reset_state_resolution_cache_for_tests()
    found = cell_remove.cell_folders(data)
    assert found.state == state_paths.vault_state_dir(data / "vault") and found.init is None
    (data / "cell-init").mkdir()
    found = cell_remove.cell_folders(data)
    there = cell_remove._new_folders(found, data, new)
    assert [path.relative_to(data) for _tree, path in found.trees()] == [
        path.relative_to(new) for _tree, path in there.trees()]
    state_migration.reset_state_resolution_cache_for_tests()
