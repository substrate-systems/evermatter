import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_collection_store_writer import store as store  # noqa: F401
from test_record_word_index import FIELDS, SPEC, change, declare, fill, key_of, retract
from test_record_word_index import world as world
from test_record_words import manifest

from evermatter import record_word_index, row_names
from evermatter import row_name_index as index
from evermatter.collection_store import tokens
from evermatter.vault_store import sidecar_registry, store_guard


@pytest.mark.parametrize("text,stopwords,expected", json.loads(
    (Path(__file__).parent / "fixtures/row_names.json").read_text(encoding="utf-8")))
def test_keys(text, stopwords, expected):
    assert list(row_names.keys(text, stopwords)) == expected


def counts(world, key):
    with closing(sqlite3.connect(index.sidecar_path(world.root))) as held:
        assert not store_guard.unclassified(held, sidecar_registry.ROW_NAMES)
        return dict(held.execute("SELECT field, n FROM counts WHERE key=?", (key,)))


def test_one_count_per_field_and_key_survives_edits_and_rebuilds(world, monkeypatch):
    books = declare(world, "books")
    rows = [{"title": f"Volume {n}", "code": n, "note": "Café" if n % 2 else "cafe"} for n in range(6)]
    fill(world, books, rows[:5])
    world.lease = False
    assert not index.run_pass(world.root)
    assert not index.sidecar_path(world.root).exists()
    world.lease = True
    assert index.run_pass(world.root)
    assert counts(world, "cafe") == {"note": 5}
    world.reads.clear()
    fill(world, books, rows[5:])
    assert index.run_pass(world.root)
    assert counts(world, "cafe") == {"note": 6}
    assert world.reads == [(books, 1)]
    monkeypatch.setenv("EVERMATTER_RECALL_ROW_NAMES", "off")
    change(world, books, key_of(world, "Volume 0", books), note="Mint")
    retract(world, books, key_of(world, "Volume 1", books))
    index.run_pass(world.root)
    assert counts(world, "cafe") == {"note": 6}
    monkeypatch.delenv("EVERMATTER_RECALL_ROW_NAMES")
    assert index.run_pass(world.root)
    assert counts(world, "cafe") == {"note": 4}
    assert counts(world, "mint") == {"note": 1}
    fill(world, books, [rows[1]])
    assert index.run_pass(world.root)
    for version in (0, 99):
        with closing(sqlite3.connect(index.sidecar_path(world.root))) as held:
            held.execute(f"PRAGMA user_version={version}")
        world.reads.clear()
        assert index.run_pass(world.root)
        assert world.reads == [(books, None)]
        assert counts(world, "cafe") == {"note": 5}


def test_new_fields_and_rules_apply_without_a_row_change(world, monkeypatch):
    gear = declare(world, "gear")
    fill(world, gear, [{"title": "Xylo Blue Dawn", "code": 1, "mood": "calm"}])
    assert index.run_pass(world.root)
    assert not counts(world, "calm")
    before = world.store.connection.execute("SELECT manifest_text FROM collection_manifests").fetchone()[0]
    world.store.revise_collection(
        gear, manifest_text=manifest("gear", {"title": "Gear", **SPEC, "fields": {**FIELDS, "mood": "string"}}),
        expected_manifest_hash=tokens.manifest_hash(before), expected_container_hash=world.store.current_guards(gear)[0],
        why="allow free text")
    assert index.run_pass(world.root)
    assert counts(world, "calm") == {"mood": 1}
    assert not counts(world, "blue dawn")
    monkeypatch.setattr(row_names, "stopwords", lambda root: frozenset({"xylo"}))
    assert index.run_pass(world.root)
    assert counts(world, "blue dawn") == {"title": 1}


def test_a_change_during_a_pass_leaves_no_state_with_other_names(world, monkeypatch, tmp_path):
    books = declare(world, "books")
    fill(world, books, [{"title": "Volume", "code": 1, "note": "Lantern"}])
    kept = tmp_path / "earlier.sqlite"
    with closing(sqlite3.connect(kept)) as copy:
        world.store.connection.backup(copy)
    only, batches = key_of(world, "Volume", books), record_word_index._batches

    def late(*args):
        monkeypatch.setattr(record_word_index, "_batches", batches)
        change(world, books, only, note="Quill")
        return batches(*args)

    monkeypatch.setattr(record_word_index, "_batches", late)
    assert index.run_pass(world.root)
    assert counts(world, "quill") == {"note": 1} and not counts(world, "lantern")
    with index.snapshot(world.root, world.store.connection) as read:
        assert read.current == {books}
    with closing(sqlite3.connect(kept)) as earlier, index.snapshot(world.root, earlier) as read:
        assert read.behind == {books}, "the index vouches for a state whose name it does not hold"


def test_a_collection_that_changes_in_every_round_stays_behind_and_holds_up_no_other(world, monkeypatch):
    moving, still = sorted((declare(world, "books"), declare(world, "gear")))
    for collection in (moving, still):
        fill(world, collection, [{"title": "Volume", "code": 1, "note": "Lantern"}])
    only, batches, rests = key_of(world, "Volume", moving), record_word_index._batches, []

    def importing(reader, collection, changed):
        read = list(batches(reader, collection, changed))
        if collection == moving:
            change(world, moving, only, note=f"Quill {len(world.reads)}")
        return read

    with monkeypatch.context() as patch:
        patch.setattr(record_word_index, "_batches", importing)
        patch.setattr(index, "request_pass", lambda _root, rest: rests.append(rest))
        assert not index.run_pass(world.root)
    assert [collection for collection, _ in world.reads] == [moving] * record_word_index.ROUNDS + [still]
    assert len(rests) == 1 and rests[0] > 0, "the pass asks for the next one, after a rest"
    with index.snapshot(world.root, world.store.connection) as read:
        assert read.current == {still} and read.behind == {moving}
    assert index.run_pass(world.root)
    with index.snapshot(world.root, world.store.connection) as read:
        assert read.current == {moving, still}


def test_a_restored_store_and_a_collection_that_fits_again(world, monkeypatch, tmp_path):
    books = declare(world, "books")
    fill(world, books, [{"title": "Lantern", "code": 1}])
    kept = tmp_path / "restored.sqlite"
    with closing(sqlite3.connect(kept)) as copy:
        world.store.connection.backup(copy)
    monkeypatch.setattr(index, "COLLECTION_ROWS", 1)
    fill(world, books, [{"title": "Quill", "code": 2}])
    assert index.run_pass(world.root)
    with index.snapshot(world.root, world.store.connection) as read:
        assert books in read.uncovered and not read.behind
    assert not counts(world, "lantern")
    world.path = kept
    with closing(sqlite3.connect(kept)) as restored:
        with index.snapshot(world.root, restored) as read:
            assert books in read.behind
        assert index.run_pass(world.root)
        with index.snapshot(world.root, restored) as read:
            assert books in read.current
    assert counts(world, "lantern") == {"title": 1}
    assert not counts(world, "quill")
