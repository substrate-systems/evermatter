"""The word index over Records rows, on a real store.

Each test names what breaks when its behaviour is missing. The expected entries come from the rows that the store holds
and from `record_words` itself, never from the index module. Collections, names and rows are invented.
"""

from __future__ import annotations

import functools
import itertools
import json
import os
import random
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_collection_row_references import path
from test_collection_store_legacy_import import CONTEXT, _capture, _items
from test_collection_store_runtime import _create
from test_collection_store_runtime import runtime as serving  # noqa: F401
from test_collection_store_writer import CID, manifest_path, manifest_text
from test_collection_store_writer import store as store
from test_record_words import assert_same_result, identity, manifest
from test_records_bulk_upsert import EVIDENCE, _evidence

from evermatter import (
    foreground_priority,
    readiness,
    record_words,
    server_runtime,
    structured_collections,
    working_set_index,
)
from evermatter import record_word_index as index
from evermatter.collection_store import connection, legacy_import, runtime, tokens, typed_storage
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import owner_principal, request_scope

FIELDS = {"title": "string", "code": "integer", "note": "string", "mood": "enum:calm,wild"}
SPEC = {"key": ["title", "code"], "fields": FIELDS}


@pytest.fixture
def world(store, monkeypatch):  # noqa: F811
    """A store that this process serves, and what each pass read of it."""
    held = SimpleNamespace(store=store, root=store.root, path=store.handle.path, lease=True, reads=[])
    monkeypatch.setattr(connection, "store_path", lambda _root: held.path)
    monkeypatch.setattr(runtime, "admitted", lambda _root: held.lease)
    batches = index._batches

    def spied(reader, collection, changed):
        held.reads.append((collection, None if changed is None else len(changed)))
        return batches(reader, collection, changed)

    monkeypatch.setattr(index, "_batches", spied)
    _evidence(store.root)
    return held


def declare(world, name: str, spec: dict = SPEC, **revised) -> str:
    title = name.title()
    world.store.create_collection(path(title), manifest(name, {"title": title, **spec, **revised}), why="declare", scaffold=False)
    return identity(name)


def fill(world, collection: str, rows: list[dict]) -> None:
    with request_scope(owner_principal()):
        for at in range(0, len(rows), 500):
            world.store.bulk_upsert_records(
                collection, rows=[{"item": row} for row in rows[at:at + 500]], why="import", source=EVIDENCE,
                expected_container_hash=world.store.current_guards(collection)[0])


def change(world, collection: str, key: str, **changes) -> None:
    container, version = world.store.current_guards(collection, key)
    world.store.update_record(collection, item_key=key, changes=changes, why="correct",
                              expected_container_hash=container, expected_item_version=version)


def retract(world, collection: str, key: str) -> None:
    container, version = world.store.current_guards(collection, key)
    world.store.retract_record(collection, item_key=key, why="entered twice",
                               expected_container_hash=container, expected_item_version=version)


def stored(world, texts=("title", "note"), names=("title",)) -> list[record_words.Row]:
    """The rows that the store holds now, as the rules define them, by collection and row id."""
    columns = ("collection_id", "row_id", "values_json", "encoding", "updated_txn", "item_key")
    found = world.store.connection.execute(
        f"SELECT {','.join(columns)} FROM items ORDER BY collection_id, row_id").fetchall()
    rows = typed_storage.hydrate(world.store.connection, [dict(zip(columns, row, strict=True)) for row in found])
    items = [(row, json.loads(row["values_json"])) for row in rows]
    return [record_words.Row(row["collection_id"], row["row_id"], row["updated_txn"], tuple(
        value for field in texts if item.get(field) is not None
        if (value := record_words.value_of(item[field], names_row=field in names)))) for row, item in items]


def exact(rows) -> set:
    """Rows with their values: two rows of the rules are equal when they are the same row, whatever they hold."""
    return {(row.collection, row.row_id, row.changed, row.values) for row in rows}


def words(*texts: str) -> tuple[record_words.Word, ...]:
    return record_words.words_of(texts, working_set_index.STOPWORDS).words


def hits(world, text: str, **options) -> set:
    return {(row.collection, row.row_id) for row in index.offered(world.root, words(text), **options).rows}


def agrees(world, *texts: str, **shape) -> None:
    """The index has read the store as it stands, and holds for these words exactly the rows that hold them."""
    offer = index.offered(world.root, words(*texts))
    asked = {stem for word in words(*texts) for stem in word.stems}
    assert not offer.behind and not offer.cut
    assert exact(offer.rows) == exact(row for row in stored(world, **shape) if any(
        asked & value.stems.union(*value.runs) for value in row.values))


def key_of(world, title: str, collection: str) -> str:
    return next(key for key, in world.store.connection.execute(
        "SELECT item_key FROM items WHERE collection_id=? AND row_id=?", (collection, row_id(world, title, collection))))


def row_id(world, title: str, collection: str) -> int:
    columns = ("row_id", "collection_id", "values_json", "encoding")
    rows = world.store.connection.execute(f"SELECT {','.join(columns)} FROM items WHERE collection_id=?", (collection,))
    return next(row["row_id"] for row in typed_storage.hydrate(
        world.store.connection, [dict(zip(columns, row, strict=True)) for row in rows.fetchall()])
        if json.loads(row["values_json"])["title"] == title)


GEAR = [{"title": "Kelvo lamp", "code": 1, "note": "zordan stand"}, {"title": "Mirtesk cable", "code": 2, "note": "halvo grip"},
        {"title": "Kelvo case", "code": 3}]


def test_which_fields_are_indexed_and_which_of_them_name_the_row(tmp_path):
    """Recall checks a served row by the same fields; an enum would make every row of a state match its word."""
    fields = {"note": "string", "code": "integer", "maker": "string", "mood": "enum:calm,wild", "title": "string"}
    text = manifest("gear", {"title": "Gear", "key": ["code", "maker"], "fields": fields})
    looked_up = text.replace("item_schema:", "title_lookup:\n  field: title\nitem_schema:")
    presented = text.replace("item_schema:", "item_presentation:\n  version: 1\n  title: title\nitem_schema:").replace(
        "view_mode: summary\n", "").replace("strategy: sqlite", "strategy: markdown-items")
    for declared, titled in ((text, False), (looked_up, True), (presented, True)):
        parsed = structured_collections.parse_manifest_bytes(tmp_path, path("Gear"), declared.encode())
        assert index.indexable_fields(parsed) == [("note", False), ("maker", True), ("title", titled)]


# ------------------------------------------------------------------ what a pass reads


def test_a_pass_reads_only_the_rows_that_changed(world):
    """Reading every row again after each save would make one save cost as much as the collection is large."""
    gear, tea = declare(world, "gear"), declare(world, "tea")
    fill(world, gear, GEAR)
    fill(world, tea, [{"title": "Haldan", "code": 1}])
    before = index.offered(world.root, words("kelvo"))
    assert set(before.behind) == {gear, tea} and not before.rows and not index.sidecar_path(world.root).exists()
    assert index.run_pass(world.root)
    assert sorted(world.reads) == sorted([(gear, None), (tea, None)])
    agrees(world, "kelvo zordan mirtesk halvo haldan")

    # A new row, a row that loses one word and gains another, and a row that is taken out.
    world.reads.clear()
    fill(world, gear, [{"title": "Zorvo hook", "code": 4, "note": "kelvo spare"}])
    change(world, gear, key_of(world, "Kelvo lamp", gear), note="miresk stand")
    gone = row_id(world, "Kelvo case", gear)
    retract(world, gear, key_of(world, "Kelvo case", gear))
    late = index.offered(world.root, words("kelvo"))
    assert late.behind == (gear,) and (gear, gone) in {(row.collection, row.row_id) for row in late.rows}
    assert index.run_pass(world.root)
    assert world.reads == [(gear, 3)]
    agrees(world, "kelvo zordan mirtesk halvo haldan miresk zorvo")
    assert (gear, gone) not in hits(world, "kelvo") and not hits(world, "zordan")

    # Nothing to do, and a control transition, which keeps the generation and changes no row.
    world.reads.clear()
    assert index.run_pass(world.root)
    world.store.record_control_transition("store_reconcile", {gear: {"counts": {}, "ids": {}}}, why="reconcile views")
    agrees(world, "kelvo")
    assert index.run_pass(world.root) and world.reads in ([], [(gear, 0)])


def test_a_bulk_write_reads_its_own_rows_in_batches(world, monkeypatch):
    """A batch bound that dropped or repeated a row would lose it from the index without a sign."""
    monkeypatch.setattr(index, "BATCH_ROWS", 7)
    gear = declare(world, "gear")
    fill(world, gear, [{"title": f"Kelvo t{n}", "code": n} for n in range(20)])
    assert index.run_pass(world.root)
    agrees(world, "kelvo")
    world.reads.clear()
    fill(world, gear, [{"title": f"Kelvo t{n}", "code": n, "note": "zordan"} for n in range(5, 23)])
    assert index.run_pass(world.root)
    assert world.reads == [(gear, 18)]
    agrees(world, "zordan")
    agrees(world, "kelvo")


def test_a_manifest_revision_that_changes_the_string_fields_reads_every_row_again(world):
    """A revision writes no row, so only the manifest's version says that the entries are of other fields."""
    gear = declare(world, "gear")
    fill(world, gear, [{**row, "mood": "calm"} for row in GEAR])
    assert index.run_pass(world.root) and not hits(world, "calm")
    assert {row.values[0].kind for row in index.offered(world.root, words("kelvo")).rows} == {record_words.NAME}
    before, changed = world.store.connection.execute(
        "SELECT manifest_text, (SELECT max(updated_txn) FROM items) FROM collection_manifests").fetchone()
    world.reads.clear()
    world.store.revise_collection(
        gear, manifest_text=manifest("gear", {"title": "Gear", **SPEC, "fields": {**FIELDS, "mood": "string"}}),
        expected_manifest_hash=tokens.manifest_hash(before), expected_container_hash=world.store.current_guards(gear)[0],
        why="moods are free text")
    assert index.offered(world.root, words("calm")).behind == (gear,)
    assert index.run_pass(world.root) and world.reads == [(gear, None)]
    assert len(hits(world, "calm")) == 3
    agrees(world, "calm kelvo", texts=("title", "note", "mood"))
    assert world.store.connection.execute("SELECT max(updated_txn) FROM items").fetchone()[0] == changed


def test_a_revision_that_gives_a_first_string_field_ends_the_reason_no_field(world):
    """A reason that outlived its manifest would keep the collection out, and no reply would say so."""
    counts = declare(world, "counts", key=["code"], fields={"code": "integer", "mood": "enum:calm,wild"})
    fill(world, counts, [{"code": 1, "mood": "calm"}])
    assert index.run_pass(world.root) and index.offered(world.root, ()).uncovered == {counts: index.NO_FIELD}
    before = world.store.connection.execute("SELECT manifest_text FROM collection_manifests").fetchone()[0]
    world.store.revise_collection(
        counts, manifest_text=manifest("counts", {"title": "Counts", "key": ["code"], "fields": {"code": "integer", "mood": "string"}}),
        expected_manifest_hash=tokens.manifest_hash(before), expected_container_hash=world.store.current_guards(counts)[0],
        why="moods are free text")
    offer = index.offered(world.root, words("calm"))
    assert offer.behind == (counts,) and not offer.uncovered
    assert index.run_pass(world.root) and len(hits(world, "calm")) == 1


def test_a_transaction_that_names_no_row_reads_every_row_again(world, tmp_path):
    """An import moves the generation and lists no rows: reading only named rows would leave its rows out for good."""
    root, source = _items(tmp_path / "old", values={"title": "Kelvo lamp", "count": 3})
    with _capture(tmp_path / "old", root, source) as (audit, captured):
        with world.store._mutation():
            legacy_import.import_legacy_collection(world.store.connection, captured, audit=audit, context=CONTEXT)
    assert index.run_pass(world.root)
    agrees(world, "kelvo", texts=("title",))
    assert world.reads == [(CID, None)]

    # The same shape of transaction on a collection that was read before: it moves the generation and has no effect row.
    world.reads.clear()
    row, declared, _ = world.store._collection(CID)
    with world.store._mutation():
        txn = world.store._txn(row, declared, "view_frame_edit", "edit the prose", "0" * 64, "0" * 64)
        world.store._insert_txn(txn, {
            **{key: txn[key] for key in ("operation", "collection_id", "transition_id", "commit_seq")},
            "before_container_hash": world.store._container(row), "after_container_hash": world.store._advance(txn)})
    assert index.offered(world.root, words("kelvo")).behind == (CID,)
    assert index.run_pass(world.root) and world.reads == [(CID, None)]


def test_a_restored_store_is_read_again(world, tmp_path):
    """After a restore the same transaction numbers come back with other rows, so a number alone proves nothing."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    kept = tmp_path / "kept.sqlite"
    with closing(sqlite3.connect(kept)) as copy:
        world.store.connection.backup(copy)
    first = key_of(world, "Kelvo lamp", gear)
    change(world, gear, first, note="miresk stand")
    assert index.run_pass(world.root) and hits(world, "miresk")

    world.path = kept
    world.reads.clear()
    assert index.offered(world.root, words("miresk")).behind == (gear,)
    with connection.open_writer(kept, lease_check=lambda: True) as handle:
        world.store = CollectionWriter(world.root, handle)
        # The restored store goes on to the same number of transactions and the same generation.
        change(world, gear, first, note="halvo stand")
        assert index.offered(world.root, words("miresk")).behind == (gear,)
        assert index.run_pass(world.root) and world.reads == [(gear, None)]
        assert not hits(world, "miresk")
        agrees(world, "kelvo halvo zordan")


def test_a_change_during_a_pass_hides_no_old_word_from_a_reader_that_stands_before_it(world, monkeypatch):
    """The pass reads the state first and the rows later. Its index must not pass for the state with other rows."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    first, batches = key_of(world, "Kelvo lamp", gear), index._batches

    def late(*args):
        monkeypatch.setattr(index, "_batches", batches)
        change(world, gear, first, note="miresk stand")
        return batches(*args)

    with closing(connection.open_reader(world.path)) as earlier:
        earlier.execute("BEGIN")
        assert earlier.execute("SELECT count(*) FROM items").fetchone()[0]
        monkeypatch.setattr(index, "_batches", late)
        assert index.run_pass(world.root)
        assert index.offered(world.root, words("zordan"), store=earlier).behind == (gear,)
    assert world.reads == [(gear, None), (gear, 1)], "the changed row alone is read again, in the same pass"
    assert hits(world, "miresk") and not hits(world, "zordan")
    agrees(world, "kelvo miresk")


def test_a_collection_that_changes_in_every_round_stays_behind_and_holds_up_no_other(world, monkeypatch):
    """An import commits again during each read. A pass that waited for its end would save nothing."""
    moving, still = sorted((declare(world, "gear"), declare(world, "tea")))
    for collection in (moving, still):
        fill(world, collection, GEAR)
    assert index.run_pass(world.root)
    first, batches, rests = key_of(world, "Kelvo lamp", moving), index._batches, []
    change(world, moving, first, note="miresk stand")
    fill(world, still, [{"title": "Zorvo hook", "code": 4}])

    def importing(reader, collection, changed):
        read = list(batches(reader, collection, changed))
        if collection == moving:
            change(world, moving, first, note=f"miresk stand {len(world.reads)}")
        return read

    world.reads.clear()
    with monkeypatch.context() as patch:
        patch.setattr(index, "_batches", importing)
        patch.setattr(index, "request_pass", lambda _root, rest: rests.append(rest))
        assert not index.run_pass(world.root)
    assert world.reads == [(moving, 1)] * index.ROUNDS + [(still, 1)]
    assert len(rests) == 1 and rests[0] > 0, "the pass asks for the next one, after a rest"
    assert index.offered(world.root, words("kelvo")).behind == (moving,)
    assert not hits(world, "miresk") and {collection for collection, _ in hits(world, "zordan")} == {moving, still}
    assert {collection for collection, _ in hits(world, "zorvo")} == {still}
    assert index.run_pass(world.root)
    agrees(world, "kelvo zordan miresk zorvo")


def test_damage_inside_the_file_is_repaired_without_a_new_row(world, monkeypatch):
    """A pass reads the list of collections and finds nothing to do. Only a lookup meets the damaged part."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    assert index.run_pass(world.root)

    def damaged(*_args):
        error = sqlite3.DatabaseError("database disk image is malformed")
        error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(index, "_lookup", damaged)
        assert index.offered(world.root, words("kelvo")).behind == (gear,)
    world.reads.clear()
    assert index.run_pass(world.root) and world.reads == [(gear, None)]
    agrees(world, "kelvo zordan")
    world.reads.clear()
    assert index.run_pass(world.root) and not world.reads, "the repair is done once"


@pytest.mark.parametrize("harm", ["deleted", "damaged", "other version", "other rules", "other store"])
def test_a_lost_or_strange_file_offers_nothing_and_is_built_again(world, harm):
    """The file is derived. Trusting a file of other rules, or failing on a damaged one, would cost a recall reply."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    assert index.run_pass(world.root)
    file = index.sidecar_path(world.root)
    if harm == "deleted":
        index.reset(world.root)
    elif harm == "damaged":
        index.reset(world.root)
        file.write_bytes(b"no database here " * 400)
    else:
        with closing(sqlite3.connect(file)) as held, held:
            held.execute({"other version": "PRAGMA user_version=99", "other rules": "UPDATE collections SET rules='0.0'",
                          "other store": "UPDATE collections SET instance='another'"}[harm])
    lost = index.offered(world.root, words("kelvo"))
    assert lost.behind == (gear,) and not lost.cut
    if harm not in ("other rules", "other store"):
        assert not lost.rows
    world.reads.clear()
    # A damaged file is dropped by the pass that meets it, and the next start builds it.
    assert index.run_pass(world.root) or (harm == "damaged" and index.run_pass(world.root))
    assert world.reads == [(gear, None)]
    agrees(world, "kelvo zordan")


def test_a_collection_that_is_never_covered_says_why_and_is_not_behind(world, monkeypatch):
    """Without the recorded reason, each reply would call such a collection behind, and each start would read it again."""
    monkeypatch.setattr(index, "COLLECTION_ROWS", 3)
    many = declare(world, "many")
    counts = declare(world, "counts", key=["code"], fields={"code": "integer", "mood": "enum:calm,wild"})
    # A plan is not a record: it is neither indexed nor missing.
    world.store.create_collection(manifest_path("planning"), manifest_text("planning"), why="declare", scaffold=False)
    world.store.append_record(CID, item={"title": "Kelvo plan", "kind": "outcome"}, why="capture")
    fill(world, many, GEAR)
    fill(world, counts, [{"code": 1, "mood": "calm"}])
    assert index.run_pass(world.root)
    assert dict(index.offered(world.root, ()).uncovered) == {counts: index.NO_FIELD}
    assert len(hits(world, "kelvo")) == 2

    fill(world, many, [{"title": "Kelvo fourth", "code": 4}])
    assert index.offered(world.root, ()).behind == (many,)
    assert index.run_pass(world.root)
    offer = index.offered(world.root, words("kelvo"))
    assert dict(offer.uncovered) == {counts: index.NO_FIELD, many: index.TOO_MANY_ROWS} and not offer.behind and not offer.rows

    # It stays uncovered while it only grows, and is read again once it fits.
    fill(world, many, [{"title": "Kelvo fifth", "code": 5}])
    assert not index.offered(world.root, ()).behind
    for title in ("Kelvo fourth", "Kelvo fifth"):
        retract(world, many, key_of(world, title, many))
    assert index.run_pass(world.root) and len(hits(world, "kelvo")) == 2
    assert dict(index.offered(world.root, ()).uncovered) == {counts: index.NO_FIELD}

    # The rows of a derived collection live in another file, so the store itself says that this index holds none.
    world.store.connection.execute("DROP TRIGGER collections_derived_fixed")
    world.store.connection.execute("UPDATE collections SET derived=1 WHERE collection_id=?", (many,))
    assert index.run_pass(world.root)
    offer = index.offered(world.root, words("kelvo"))
    assert dict(offer.uncovered) == {counts: index.NO_FIELD, many: index.DERIVED} and not offer.behind and not offer.rows


# ------------------------------------------------------------------ cuts, starts and the lease


def test_a_cut_pass_keeps_what_it_read_and_the_next_one_goes_on(world, monkeypatch):
    """Without a commit for each collection, a service that restarts often would never finish its first pass."""
    monkeypatch.setattr(index, "BATCH_ROWS", 1)
    names = sorted(declare(world, name) for name in ("gear", "tea", "tools"))
    for collection in names:
        fill(world, collection, GEAR)
    cut, checks = threading.Event(), []
    # The first collection takes one check and one for each of its three rows; the second is cut after its first row.
    monkeypatch.setattr(foreground_priority, "yield_to_foreground", lambda: checks.append(1) or (len(checks) == 6 and cut.set()))
    original = index._go_on

    def go_on(root):
        original(root)
        if cut.is_set():
            raise foreground_priority.BulkCancelled

    monkeypatch.setattr(index, "_go_on", go_on)
    assert not index.run_pass(world.root, stop=cut)
    offer = index.offered(world.root, words("kelvo"))
    assert offer.behind == tuple(names[1:]) and {row.collection for row in offer.rows} == {names[0]}
    cut.clear()
    world.reads.clear()
    assert index.run_pass(world.root)
    assert world.reads == [(name, None) for name in names[1:]]
    agrees(world, "kelvo mirtesk")


def test_one_collection_that_cannot_be_read_does_not_keep_the_others_out(world, monkeypatch):
    gear, tea = sorted((declare(world, "gear"), declare(world, "tea")))
    for collection in (gear, tea):
        fill(world, collection, GEAR)
    fields = index._fields

    def unreadable(store, root, now):
        if now.collection == gear:
            raise typed_storage.TypedStorageError("a fragment is missing")
        return fields(store, root, now)

    monkeypatch.setattr(index, "_fields", unreadable)
    assert not index.run_pass(world.root)
    offer = index.offered(world.root, words("kelvo"))
    assert offer.behind == (gear,) and {row.collection for row in offer.rows} == {tea}


@pytest.fixture
def starts(tmp_path, monkeypatch):
    """A vault whose passes only count, and wait where a test asks them to."""
    held = SimpleNamespace(root=tmp_path.resolve(), begun=[], open=threading.Event(), entered=threading.Event())
    held.open.set()

    def counted(root, *, stop):
        held.begun.append(time.monotonic())
        held.entered.set()
        assert held.open.wait(10)
        return True

    monkeypatch.setattr(index, "run_pass", counted)
    monkeypatch.setattr(index, "JOIN_SECONDS", 0.2)
    yield held
    held.open.set()
    index.stop(held.root)


def ended(held) -> bool:
    """Whether the vault's pass thread came to its end by itself."""
    thread = index._SERVED[held.root].thread
    if thread is not None:
        thread.join(10)
    return index._SERVED[held.root].thread is None


def test_starts_join_and_a_start_during_a_pass_makes_one_more(starts):
    """A burst of saves must make one pass, and a save during a pass must not be missed by it."""
    assert not index.request_pass(starts.root), "nothing serves this vault yet"
    asked = time.monotonic()
    index.start(starts.root)
    assert all(index.request_pass(starts.root) for _ in range(5))
    assert ended(starts) and len(starts.begun) == 1 and starts.begun[0] - asked >= 0.2

    starts.open.clear()
    starts.entered.clear()
    assert index.request_pass(starts.root) and starts.entered.wait(10)
    assert index.request_pass(starts.root) and index.request_pass(starts.root)
    assert len(starts.begun) == 2
    starts.open.set()
    assert ended(starts) and len(starts.begun) == 3


def test_no_commit_wakes_a_pass_that_rests(starts, monkeypatch):
    """The commits of a long import would start one full pass right after the other."""
    def left_behind(root, *, stop):
        starts.begun.append(time.monotonic())
        if len(starts.begun) == 1:
            assert index.request_pass(root) and index.request_pass(root, rest=1.0) and index.request_pass(root)
        return False

    monkeypatch.setattr(index, "run_pass", left_behind)
    index.start(starts.root)
    assert ended(starts) and len(starts.begun) == 2 and starts.begun[1] - starts.begun[0] >= 1.0


def test_a_pass_that_fails_leaves_the_next_start_working(starts, monkeypatch):
    monkeypatch.setattr(index, "run_pass", lambda root, *, stop: starts.begun.append(1) or 1 / 0)
    index.start(starts.root)
    assert ended(starts)
    assert index.request_pass(starts.root) and ended(starts) and len(starts.begun) == 2


@pytest.mark.parametrize("lasting", (False, True))
def test_a_pass_that_failed_is_tried_once_more_by_itself(starts, monkeypatch, lasting):
    """The read engine asks for no pass, so without a commit the index would stay behind for good."""
    def run(_root, *, stop):
        starts.begun.append(1)
        return len(starts.begun) == 2 and not lasting

    monkeypatch.setattr(index, "RETRY_SECONDS", 0.1)
    monkeypatch.setattr(index, "run_pass", run)
    index.start(starts.root)
    until = time.monotonic() + 10
    while len(starts.begun) < 2 and time.monotonic() < until:
        time.sleep(0.02)
    time.sleep(1.0)
    assert len(starts.begun) == 2


def test_a_thread_that_cannot_start_does_not_end_the_passes(starts, monkeypatch):
    def refused(_thread):
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refused)
        index.start(starts.root)
        assert not index.request_pass(starts.root)
    assert index.request_pass(starts.root) and ended(starts) and len(starts.begun) == 1


def test_a_stopped_service_starts_no_pass(starts, monkeypatch):
    monkeypatch.setattr(index, "JOIN_SECONDS", 30.0)
    index.start(starts.root)
    thread = index._SERVED[starts.root].thread
    index.stop(starts.root)
    assert not thread.is_alive() and not starts.begun and not index.request_pass(starts.root)


def test_the_service_starts_a_pass_at_its_start_and_ends_the_passes_at_its_stop(starts, monkeypatch):
    """Without the service's start, no commit starts a pass either, and the index would never be built."""
    monkeypatch.setenv("EVERMATTER_RECALL_RECORD_WORDS", "on")
    activation = server_runtime.LocalRuntimeActivation(starts.root)
    monkeypatch.setattr(activation, "_start_component",
                        lambda label, starter: starter(starts.root) if label == "Records word index" else None)
    for step in ("_downgrade_recall_runtime", "_wait_for_recall_seed", "_wait_for_required_admission"):
        monkeypatch.setattr(activation, step, lambda: None)
    monkeypatch.setattr(activation, "_start_matrix_warmup", lambda _root: None)
    try:
        activation._activate()
        assert starts.entered.wait(10) and index.request_pass(starts.root)
        activation._stop_background_workers()
        assert not index.request_pass(starts.root)
    finally:
        readiness.reset()


@pytest.mark.parametrize("value", [None, "off", "", "1"])
def test_a_service_with_the_setting_off_starts_no_pass_and_follows_no_commit(starts, monkeypatch, value):
    """The setting is off by default, so a service writes no index that nobody reads."""
    if value is None:
        monkeypatch.delenv("EVERMATTER_RECALL_RECORD_WORDS", raising=False)
    else:
        monkeypatch.setenv("EVERMATTER_RECALL_RECORD_WORDS", value)
    monkeypatch.setattr(runtime, "_FOLLOWERS", [])
    server_runtime.LocalRuntimeActivation(starts.root)._start_record_word_index(starts.root)
    assert not index.request_pass(starts.root) and runtime._FOLLOWERS == []


def test_a_process_without_the_lease_writes_nothing(world, monkeypatch):
    """Two writers of one file would undo each other, and the process without the lease may hold an old store."""
    gear, tea = sorted((declare(world, "gear"), declare(world, "tea")))
    for collection in (gear, tea):
        fill(world, collection, GEAR)
    world.lease = False
    assert not index.run_pass(world.root) and not index.sidecar_path(world.root).exists()

    # The lease goes while a pass runs: it ends before the next collection.
    world.lease = True
    visit = index._visit

    def last(*args):
        visit(*args)
        world.lease = False

    monkeypatch.setattr(index, "_visit", last)
    assert not index.run_pass(world.root)
    assert index.offered(world.root, words("kelvo")).behind == (tea,)


def test_the_service_starts_a_pass_when_it_gets_the_lease_and_after_a_commit(serving, monkeypatch):  # noqa: F811
    """Without the start on admission, a service that waits for the lease at its start would index nothing until a save."""
    asked = []
    monkeypatch.setattr(runtime, "_FOLLOWERS", [])
    monkeypatch.setattr(index, "request_pass", lambda root: asked.append(root) or True)
    monkeypatch.setattr(runtime._Publisher, "run", lambda self: None)
    serving.manager.ensure_writer()
    token = serving.manager._fencing_token
    assert not runtime.admitted(serving.root), "a runtime that serves no vault here holds nothing"
    monkeypatch.setitem(runtime._SERVING, serving.root, serving)
    assert runtime.admitted(serving.root) and not runtime.admitted(serving.root / "elsewhere")
    index.start(serving.root)
    asked.clear()
    serving.record_admission(token)
    assert asked == [serving.root]
    asked.clear()
    # A commit stands also when what follows it cannot start.
    runtime.follow_commits(lambda root: 1 / 0)
    _create(serving)
    assert asked and set(asked) == {serving.root}
    asked.clear()
    with serving.checkout() as writer:
        writer.connection.execute("SELECT count(*) FROM items").fetchone()
    assert not asked, "a read is no commit"
    index.stop(serving.root)
    monkeypatch.setattr(serving.manager, "_fencing_token", None)
    assert not runtime.admitted(serving.root)


# ------------------------------------------------------------------ the lookup


NAMES = [f"{start}{end}" for start in ("kel", "zor", "hal", "mir") for end in ("vo", "dan", "tesk")]
RUNS = ["\u6771\u4eac\u90fd", "\u4eac\u90fd\u99c5", "\u5ead\u5712\u6a4b", "\u6a4b\u6771\u4eac", "\u5712\u82b1\u8336"]


def phrase(pick: random.Random, longest: int) -> str:
    """Invented words, runs of a script without spaces, and both in one text."""
    # The first names are common and the last ones rare, so that some stems stand past the bound and some within it.
    weights = [2.0 ** -at for at in range(len(NAMES))]
    parts = pick.choices(NAMES, weights, k=pick.randint(1, longest))
    parts += [pick.choice("(\uff08").join(pick.choices(RUNS, k=pick.randint(1, 2)))] if pick.random() < 0.3 else []
    pick.shuffle(parts)
    return " ".join(parts)


@pytest.fixture
def crowd(world):
    """Four collections of generated rows, some changed or taken out after the first pass, and the index of them."""
    pick = random.Random(7)
    collections = [declare(world, name) for name in "abcd"]
    for at, collection in enumerate(collections):
        fill(world, collection, [{"title": phrase(pick, 3), "code": n, **({"note": phrase(pick, 7)} if pick.random() < 0.6 else {})}
                                 for n in range((150, 60, 30, 4)[at])])
    assert index.run_pass(world.root)
    keys = world.store.connection.execute("SELECT collection_id, item_key FROM items ORDER BY row_id").fetchall()
    for collection, key in pick.sample(keys, 5):
        change(world, collection, key, note=phrase(pick, 7))
    for collection, key in pick.sample(keys, 3):
        retract(world, collection, key)
    assert index.run_pass(world.root)
    world.pick, world.collections, world.rows = pick, collections, stored(world)
    return world


def turn(pick: random.Random) -> tuple[tuple[record_words.Word, ...], set[str]]:
    said = pick.sample(NAMES, pick.randint(1, 4)) + pick.sample(RUNS, pick.randint(0, 2))
    pick.shuffle(said)
    asked = words(pick.choice(["", " "]).join(said) if pick.random() < 0.2 else " ".join(said))
    return asked, {stem for word in asked for stem in word.stems if pick.random() < 0.8}


def oracle(world):
    """What the index must offer: one row more than the bound for each stem, pair of stems and stem in a named collection."""
    # The index numbers the collections in the order of their ids, and reads its entries in that order.
    rows = [((row.collection, row.row_id, row.changed, row.values), [value.stems.union(*value.runs) for value in row.values])
            for row in stored(world)]

    @functools.cache
    def first(stems, name=None):
        return {row for row, _ in itertools.islice(
            (entry for entry in rows if name in (None, entry[0][0]) and any(stems <= value for value in entry[1])),
            record_words.WORD_ROWS + 1)}

    def narrowed(asked, named, uncommon) -> set:
        stems = {frozenset((stem,)) for word in asked for stem in word.stems}
        common = frozenset().union(*(stem for stem in stems if len(first(stem)) > record_words.WORD_ROWS))
        pairs = {frozenset((one, two)) for at, word in enumerate(asked) for other in asked[at + 1:]
                 for one in word.stems if one not in other.stems for two in other.stems if two not in word.stems}
        return set().union(*(first(stem) for stem in stems), *(first(stem, name) for stem in stems for name in named),
                           *(first(pair) for pair in pairs if pair <= common and (uncommon is None or pair <= uncommon)))

    return narrowed


def test_what_the_index_offers_gives_the_rules_the_same_result_as_every_row(crowd):
    """The index may only narrow what the rules see. A row that it holds back must never change what a reply serves."""
    narrowed, left_out, served, paired = oracle(crowd), 0, 0, 0
    for number in range(120):
        asked, rare = turn(crowd.pick)
        named = crowd.pick.sample(crowd.collections, crowd.pick.randint(0, 2))
        offer = index.offered(crowd.root, asked, named, uncommon=rare)
        assert offer.words == asked and not offer.cut and not offer.behind
        # Asked for by a function, the counts are of the stems that rows hold, and the offer is the same.
        counted: list[str] = []
        lazy = index.offered(crowd.root, asked, named, uncommon=lambda held, seen=counted, few=rare: seen.extend(held) or few & set(held))
        held = set().union(*(value.stems.union(*value.runs) for row in crowd.rows for value in row.values))
        assert exact(lazy.rows) == exact(offer.rows) and counted == [
            stem for stem in dict.fromkeys(stem for word in asked for stem in word.stems) if stem in held]
        assert exact(offer.rows) == narrowed(asked, named, rare) and len(offer.rows) == len(exact(offer.rows))
        want = record_words.select(asked, crowd.rows, uncommon=rare, named=named)
        assert_same_result(record_words.select(asked, offer.rows, uncommon=rare, named=named), want)
        if number % 3 == 0:
            # Without page counts every pair is looked up, and the rules get the same rows and more.
            every = index.offered(crowd.root, asked, named)
            assert exact(every.rows) == narrowed(asked, named, None)
            assert_same_result(record_words.select(asked, every.rows, uncommon=rare, named=named), want)
            paired += len(every.rows) > len(offer.rows)
        stems = {stem for word in asked for stem in word.stems}
        left_out += len(offer.rows) < sum(any(stems & value.stems.union(*value.runs) for value in row.values) for row in crowd.rows)
        served += bool(want.matches)
    # The property holds over nothing unless many turns leave rows out, serve something and skip a pair.
    assert left_out > 60 and served > 60 and paired > 5, (left_out, served, paired)


def test_a_deadline_gives_whole_words_or_none(world, monkeypatch):
    """A word whose lookup was cut would look rare, and the rules would serve a chance match as a distinctive one."""
    pick = random.Random(3)
    gear = declare(world, "gear")
    fill(world, gear, [{"title": phrase(pick, 5), "code": n} for n in range(90)])
    assert index.run_pass(world.root)
    narrowed, clock = oracle(world), SimpleNamespace(now=0.0)

    def monotonic():
        clock.now += 1
        return clock.now

    asked = words(f"{NAMES[0]} {NAMES[1]} {NAMES[2]} {RUNS[0]}")
    uncommon = {stem for word in asked for stem in word.stems}
    named = [gear]
    monkeypatch.setattr(index, "time", SimpleNamespace(monotonic=monotonic))
    lengths = set()
    for deadline in range(1, 400):
        clock.now = 0.0
        offer = index.offered(world.root, asked, named, uncommon=uncommon, deadline=deadline)
        lengths.add(len(offer.words))
        assert offer.words == asked[:len(offer.words)] and offer.cut == (len(offer.words) < len(asked))
        assert exact(offer.rows) == narrowed(offer.words, named, uncommon) and not offer.behind
        if not offer.cut:
            break
    assert lengths == set(range(len(asked) + 1))


def test_a_caller_s_reader_of_the_store_is_used_instead_of_a_second_one(world, monkeypatch):
    """Recall leaves one reader free for the agent's own query, so the lookup must not take another."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    assert index.run_pass(world.root)
    with closing(connection.open_reader(world.path)) as reader:
        monkeypatch.setattr(connection, "store_reader", None)
        with monkeypatch.context() as alone:
            alone.setattr(connection, "open_reader", None)
            offer = index.offered(world.root, words("kelvo"), store=reader)
            assert len(offer.rows) == 2 and not offer.behind
        # A caller whose snapshot is older than the index cannot vouch for the rows that it offers.
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM items").fetchone()
        fill(world, gear, [{"title": "Kelvo hook", "code": 4}])
        assert index.run_pass(world.root)
        assert index.offered(world.root, words("kelvo"), store=reader).behind == (gear,)
        reader.execute("COMMIT")
        assert not index.offered(world.root, words("kelvo"), store=reader).behind


@pytest.mark.parametrize("why", ["the store lacks it", "it holds no records now"])
def test_a_collection_that_left_the_store_offers_no_row_and_counts_as_behind(world, why):
    """Between two passes the index holds rows of a collection that no reader can admit. The others stay served."""
    gear, tea = declare(world, "gear"), declare(world, "tea")
    for collection in (gear, tea):
        fill(world, collection, GEAR)
    assert index.run_pass(world.root)
    # The rules see the store through a reader; this one shows it as it stands after the change.
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as later:
        world.store.connection.backup(later)
        later.execute("PRAGMA foreign_keys=OFF")
        later.execute({"the store lacks it": "DELETE FROM collections WHERE collection_id=?",
                       "it holds no records now": "UPDATE collections SET type_name='other' WHERE collection_id=?"}[why], (gear,))
        offer = index.offered(world.root, words("kelvo"), store=later)
    assert offer.behind == (gear,) and {row.collection for row in offer.rows} == {tea}


#: A pass in a process of its own. It ends at once, without any clean-up, at the point that it is told.
PASS = """
import os, sys, time
from pathlib import Path
from evermatter import record_word_index as index
from evermatter.collection_store import connection, runtime
root, store, start, ends = sys.argv[1:]
connection.store_path = lambda _root: Path(store)
runtime.admitted = lambda _root: True
visit, batches, seen = index._visit, index._batches, []
def visited(*args):
    seen.append(args)
    if ends == "between" and len(seen) == 2:
        os._exit(9)
    visit(*args)
def halfway(*args):
    for at, batch in enumerate(batches(*args)):
        if ends == "inside" and len(seen) == 2 and at == 1:
            os._exit(9)
        yield batch
index._visit, index._batches, index.BATCH_ROWS = visited, halfway, 20
print("ready", flush=True)
while not Path(start).exists():
    time.sleep(0.001)
print(index.run_pass(Path(root)), flush=True)
"""


def passes(world, tmp_path, count: int, ends: str = "never") -> list[subprocess.Popen]:
    """This many processes, each about to run a pass. They start together when the file `start` stands."""
    env = os.environ | {"PYTHONPATH": str(Path(index.__file__).parents[1])}
    running = [subprocess.Popen([sys.executable, "-c", PASS, str(world.root), str(world.path), str(tmp_path / "start"), ends],
                                env=env, stdout=subprocess.PIPE, text=True) for _ in range(count)]
    for each in running:
        assert each.stdout.readline() == "ready\n"
    return running


def contents(world) -> list[tuple]:
    """Every entry of the file, by its collection and row."""
    with closing(index._open(world.root)) as held:
        names = {read.number: collection for collection, read in index._held(held).items()}
        size = index._ROWS * index._POSITIONS
        return sorted((names[key // size], key % size, *entry) for key, *entry in held.execute(
            "SELECT rowid, stems, runs, kind, changed FROM entries"))


def fresh(world) -> list[tuple]:
    index.reset(world.root)
    assert index.run_pass(world.root)
    return contents(world)


@pytest.mark.parametrize("ends", ["between", "inside"])
def test_a_process_that_dies_in_a_pass_leaves_whole_collections_only(world, tmp_path, ends):
    collections = sorted(declare(world, name) for name in ("gear", "tea", "tools"))
    for collection in collections:
        fill(world, collection, [{"title": f"Kelvo strap {n}", "code": n} for n in range(60)])
    one, = passes(world, tmp_path, 1, ends)
    (tmp_path / "start").touch()
    assert one.wait(60) == 9 and one.stdout.read() == ""
    offer = index.offered(world.root, words("kelvo"))
    assert offer.behind == tuple(collections[1:]) and {row.collection for row in offer.rows} == {collections[0]}
    assert {entry[0] for entry in contents(world)} == {collections[0]}
    assert index.run_pass(world.root) and not index.offered(world.root, words("kelvo")).behind
    assert contents(world) == fresh(world)


def test_two_processes_that_pass_at_once_leave_the_index_of_one(world, tmp_path):
    """The file stays whole. This proves nothing about the writer lease, whose check these processes replace."""
    for name in ("gear", "tea", "tools"):
        fill(world, declare(world, name), [{"title": f"Kelvo strap {n}", "code": n} for n in range(200)])
    asked, looks = words("strap 7 kelvo"), 0
    two = passes(world, tmp_path, 2)
    (tmp_path / "start").touch()
    while any(each.poll() is None for each in two):
        # A lookup beside them raises nothing, and vouches only for what was committed whole.
        offer, looks = index.offered(world.root, asked), looks + 1
        assert offer.behind or len(offer.rows) == record_words.WORD_ROWS + 1
    assert [each.returncode for each in two] == [0, 0] and looks
    # A pass that found the file busy says so, and another start goes on. At least one of them did all.
    assert "True\n" in [each.stdout.read() for each in two]
    assert not index.offered(world.root, asked).behind
    assert contents(world) == fresh(world)


def test_a_common_word_is_read_to_its_bound(world):
    """Without the bound, one common word would read its whole posting list on every message."""
    with closing(index._open(world.root)) as held:
        with index._writing(held):
            held.executemany("INSERT INTO entries (rowid, stems, runs, kind, changed) VALUES (?,?,'','name',1)", (
                (((1 + n % 2) * index._ROWS + n) * index._POSITIONS, "kelvo zordan" if n % 2 else "kelvo") for n in range(20_000)))
        steps = []
        held.set_progress_handler(lambda: steps.append(1), 100)
        for stems, number in ((("kelvo",), None), (("kelvo", "zordan"), None), (("kelvo",), 2)):
            steps.clear()
            assert len(index._holding(held, stems, number)) == record_words.WORD_ROWS + 1
            assert len(steps) < 20, (stems, number)


def test_a_lookup_waits_for_no_writer_and_writes_nothing(world):
    """A reply that waited for the pass would be slow exactly after a large import."""
    gear = declare(world, "gear")
    fill(world, gear, GEAR)
    assert index.run_pass(world.root)
    before = index.offered(world.root, words("kelvo"))
    file = index.sidecar_path(world.root)
    with closing(index._open(world.root)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("DELETE FROM entries")
        begun = time.monotonic()
        assert index.offered(world.root, words("kelvo")) == before and len(before.rows) == 2
        assert time.monotonic() - begun < index.BUSY_TIMEOUT_SECONDS
        writer.execute("ROLLBACK")
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        writer.execute("PRAGMA journal_mode=DELETE")
        writer.execute("BEGIN EXCLUSIVE")
        # Even a file that nobody may read costs no wait: the collections are behind for this reply.
        begun = time.monotonic()
        assert index.offered(world.root, words("kelvo")).behind == (gear,)
        assert time.monotonic() - begun < index.BUSY_TIMEOUT_SECONDS
        writer.execute("ROLLBACK")
    held = file.read_bytes()
    index.offered(world.root, words("kelvo"), [gear])
    assert file.read_bytes() == held
