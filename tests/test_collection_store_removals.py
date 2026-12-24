"""The history checker accepts a removal event and refuses every change that none stands behind.

No released code makes a removal, so `forget` below cuts a store the way OpenSpec
forget-a-statement-everywhere D3 orders it: a trial cut that is undone gives the new numbers, then the
removal event is written while the history is whole, then the real cut follows, in one transaction.
People and texts are invented.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from contextlib import closing

import pytest
from test_collection_store_edit_back import passes
from test_collection_store_export import migrated_and_written, preview_id, run_export
from test_collection_store_history import _import_history
from test_collection_store_legacy_import import CONTEXT, _capture, _items
from test_collection_store_migration import WORK, env, printed, stop_writer  # noqa: F401
from test_collection_store_service import call
from test_collection_store_summary import summary_text
from test_collection_store_writer import (
    CID,
    KEY,
    OTHER,
    log_manifest_text,
    manifest_path,
    manifest_text,
)
from test_collection_store_writer import store as store
from test_record_timeline_schema import LAMPS, equipment_manifest

from evermatter import mutation_terminal, planning, record_governance
from evermatter.collection_store import (
    capability,
    chain,
    connection,
    edit_back,
    history,
    legacy_import,
    legacy_originals,
    ownership,
    removals,
    schema,
    tokens,
    typed_storage,
    views,
)
from evermatter.collection_store.preview import preview_store
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope

WORDS, LEFT = "Mira swims", "removed on request"
KEPT = "John Smithson rows"  # A lookalike that no removal here names.


# --- the cut that a later release will make ---------------------------------------------------------------------


def swap(value, old, new):
    if isinstance(value, str):
        return value.replace(old, new)
    if isinstance(value, list):
        return [swap(entry, old, new) for entry in value]
    if isinstance(value, dict):
        return {name: swap(entry, old, new) for name, entry in value.items()}
    return value


def triggers(conn):
    return sorted(conn.execute("SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger'"))


def lifted(conn, table, statement, parameters=(), *, verb="UPDATE"):
    """Run one change of a history table with exactly that table's triggers on ``verb`` away."""
    taken = conn.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? "
                         "AND sql LIKE ?", (table, f"%BEFORE {verb}%")).fetchall()
    for name, _ in taken:
        conn.execute(f'DROP TRIGGER "{name}"')
    conn.execute(statement, parameters)
    for _, sql in taken:
        conn.execute(sql)


def cut(conn, cid, old, new):
    """Cut `old` from every history row of one collection, decoding and encoding values; yield after each change."""
    for name in ("why", "receipt_json", "legacy_event_json"):
        lifted(conn, "txns", f"UPDATE txns SET {name}=replace({name},?,?) WHERE collection_id=? AND instr({name},?)",
               (old, new, cid, old))
        yield
    current = conn.execute("SELECT manifest_version FROM collections WHERE collection_id=?", (cid,)).fetchone()[0]
    lifted(conn, "collection_manifests",
           "UPDATE collection_manifests SET manifest_text=replace(manifest_text,?1,?2),schema_json=replace(schema_json,?1,?2) "
           "WHERE collection_id=?3 AND manifest_version<>?4 AND instr(manifest_text,?1)", (old, new, cid, current))
    yield
    conn.execute("UPDATE item_rows SET values_json=replace(values_json,?,?),body=replace(body,?,?) "
                 "WHERE collection_id=? AND retracted_txn IS NOT NULL", (old, new, old, new, cid))
    yield
    lifted(conn, "timeline_points", "UPDATE timeline_points SET value_json=replace(value_json,?,?) WHERE row_id IN "
           "(SELECT row_id FROM item_rows WHERE collection_id=?)", (old, new, cid))
    yield
    for row_id, version, encoding, generation in conn.execute(
            "SELECT v.row_id,v.row_version,v.encoding,v.payload_generation FROM version_identity v "
            "JOIN item_rows i ON i.row_id=v.row_id WHERE i.collection_id=? ORDER BY 1,2", (cid,)).fetchall():
        values, body = typed_storage.version_values(conn, row_id, version)
        if old not in json.dumps([values, body]):
            continue
        values, body = swap(values, old, new), body.replace(old, new)
        if encoding == typed_storage.JSON_V1:
            table, stored = "item_versions", {"values_json": typed_storage.canonical_json(values)}
        else:
            layout = typed_storage.version_layout(conn, cid, generation)
            table = layout.version_table
            stored = dict(zip((*layout.value_columns, "r"),
                              typed_storage.encode_row(layout, values, connection=conn), strict=True))
        stored["body"] = body
        lifted(conn, table, f"UPDATE {table} SET {','.join(f'{name}=?' for name in stored)} "
               "WHERE row_id=? AND row_version=?", (*stored.values(), row_id, version))
        yield


def numbers(conn, cid):
    events = {txn["event_hash"]: history.removed_event_number(conn, txn)
              for txn in history.transactions(conn, cid) if txn["operation"] != removals.OPERATION}
    descriptions = {f"{version}:{stored}": history.removed_description_number(conn, cid, version)
                    for version, stored in conn.execute("SELECT manifest_version,manifest_hash FROM "
                                                        "collection_manifests WHERE collection_id=?", (cid,)).fetchall()}
    return events, descriptions


def forget(writer, cid=CID, old=WORDS, new=LEFT, *, step=lambda: None):
    """Cut `old` from the collection under one removal; returns what the removal names."""
    conn = writer.connection
    with writer._mutation():
        before = numbers(conn, cid)
        conn.execute("SAVEPOINT trial")
        for _ in cut(conn, cid, old, new):
            step()
        after = numbers(conn, cid)
        conn.execute("ROLLBACK TO trial")
        conn.execute("RELEASE trial")
        step()
        # An import's own number covers none of the rows that it wrote, so the list of a removal always names it.
        imports = {digest for digest, in conn.execute("SELECT event_hash FROM txns WHERE collection_id=? AND "
                   "operation='legacy_import' AND legacy_event_json IS NULL", (cid,))}
        events, descriptions = ([f"{key}:{number}" for key, number in now.items() if number != then[key] or key in imports]
                                for then, now in zip(before, after, strict=True))
        name(writer, events, descriptions, cid=cid)
        step()
        for _ in cut(conn, cid, old, new):
            step()
    step()
    return events, descriptions


def name(writer, events=(), descriptions=(), *, cid=CID, form=removals.FORMAT, **counts):
    return writer.record_control_transition(removals.OPERATION, {cid: {
        "counts": {"format": form, **counts}, "ids": {removals.EVENTS: list(events), removals.DESCRIPTIONS: list(descriptions)},
    }}, why="removed on request")


# --- a store that holds the words -------------------------------------------------------------------------------


def create(store, form="json", profile="records"):
    text = manifest_text(profile)
    store.create_collection(manifest_path(profile), summary_text(text) if form == "summary" else text,
                            why="capture", scaffold=False)
    if form in (typed_storage.TYPED_V1, typed_storage.TYPED_V2):
        for _ in range(16):
            if store.migrate_typed_encoding(CID, encoding=form) == "ready":
                return
        raise AssertionError("the typed conversion did not finish")


def add(store, title, key=KEY, **arguments):
    return store.append_record(CID, item={"title": title}, item_key=key, why=arguments.pop("why", "capture"), **arguments)


def change(store, title, key=KEY, **arguments):
    container, version = store.current_guards(CID, key)
    return store.update_record(CID, item_key=key, changes={"title": title}, expected_container_hash=container,
                               expected_item_version=version, why=arguments.pop("why", "correct"), **arguments)


def retract(store, key=KEY):
    container, version = store.current_guards(CID, key)
    return store.retract_record(CID, item_key=key, expected_container_hash=container, expected_item_version=version,
                                why="entered twice")


def revise(store, old, new):
    text = store.connection.execute("SELECT manifest_text FROM collection_manifests ORDER BY manifest_version DESC").fetchone()[0]
    return store.revise_collection(CID, manifest_text=text.replace(old, new),
                                   expected_manifest_hash=hashlib.sha256(text.encode()).hexdigest(),
                                   expected_container_hash=store.current_guards(CID)[0], why="revise")


def held(conn):
    """Every stored text, typed values decoded, as one string."""
    versions = conn.execute("SELECT row_id,row_version FROM version_identity ORDER BY 1,2").fetchall()
    history_rows = [conn.execute(f"SELECT * FROM {table}").fetchall()
                    for table in ("txns", "collection_manifests", "item_rows", "timeline_points")]
    return repr((history_rows, [typed_storage.version_values(conn, *version) for version in versions]))


def cold(conn, cid=CID):
    return history.verify(conn, cid, proofs=history.PrefixProofs())


def copied(store, tmp_path, number=0):
    """The store's bytes as another program finds them now, journal included."""
    target = tmp_path / f"copy-{number}"
    target.mkdir()
    for suffix in ("", "-wal"):
        source = store.handle.path.with_name(store.handle.path.name + suffix)
        if source.exists():
            shutil.copyfile(source, target / ("collections.sqlite" + suffix))
    return target / "collections.sqlite"


def verified_everywhere(store, tmp_path, cid=CID, item=None):
    """Prove the history cold, warm, by inspection, in a store copy and after a restart that then writes."""
    cold(store.connection, cid)
    assert history.verify(store.connection, cid, proofs=store.handle.release_cache.history)
    assert store.inspect_collection(cid)["audit"]["status"] in ("ok", "gap", "acknowledged_gap")
    published = tmp_path / "published.sqlite"
    with closing(sqlite3.connect(published)) as target:
        store.connection.backup(target)
        chain.verify_store_chain(target)
        cold(target, cid)
    path, root = store.handle.path, store.root
    store.handle.close()
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        reopened = CollectionWriter(root, handle)
        saved = reopened.append_record(cid, item=item or {"title": "A later row"}, why="capture")
        assert saved["outcome"] == "committed"
        cold(reopened.connection, cid)


# --- what a removal may cut -------------------------------------------------------------------------------------


@pytest.mark.parametrize("form,profile", [
    ("json", "records"), ("summary", "records"), (typed_storage.TYPED_V1, "records"),
    (typed_storage.TYPED_V2, "records"), ("json", "planning"), (typed_storage.TYPED_V2, "planning"),
])
def test_a_cut_row_verifies_in_every_storage_form(store, tmp_path, form, profile):
    create(store, form, profile)
    add(store, WORDS, body=f"{WORDS} every week.\n", why=f"because {WORDS}")
    add(store, KEPT, OTHER)
    change(store, "Quiet")
    change(store, "Quiet", body="Nothing here.\n")
    before = triggers(store.connection)

    events, descriptions = forget(store)

    assert len(events) == 2 and not descriptions  # The append, and the update that still had the old body.
    assert WORDS not in held(store.connection) and KEPT in held(store.connection)
    assert triggers(store.connection) == before
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        store.connection.execute("UPDATE txns SET why='other'")
    verified_everywhere(store, tmp_path)


def test_an_update_and_a_retraction_after_a_cut_version_need_no_removal(store, tmp_path):
    create(store, "summary")
    for key, title in ((KEY, "First"), (OTHER, "Second")):
        add(store, title, key, body=f"{WORDS}.\n")
        change(store, title, key, body="Quiet.\n")
    events, _ = forget(store)
    assert len(events) == 2
    change(store, "First again")
    retract(store, OTHER)
    assert WORDS not in held(store.connection)
    verified_everywhere(store, tmp_path)


def test_a_retracted_row_is_cut_in_place_and_its_key_still_accepts_a_write(store, tmp_path):
    create(store, "summary")
    add(store, "First", body=f"{WORDS}.\n")
    retract(store)
    row = "SELECT row_version,retracted_txn,payload_hash FROM item_rows"
    before = store.connection.execute(row).fetchall()
    forget(store)
    assert store.connection.execute(row).fetchall() == before
    assert WORDS not in held(store.connection)
    cold(store.connection)
    assert add(store, "First")["outcome"] == "committed"
    verified_everywhere(store, tmp_path)


def test_only_the_newest_of_two_removals_from_one_event_counts(store, tmp_path):
    create(store)
    add(store, "First", body=f"{WORDS}. {KEPT}.\n")
    change(store, "First", body="Quiet.\n")
    (first,), _ = forget(store)
    (second,), _ = forget(store, old=KEPT)
    assert first.split(":")[0] == second.split(":")[0] and first != second
    assert KEPT not in held(store.connection)
    verified_everywhere(store, tmp_path)


def test_a_cut_description_verifies_with_the_events_under_it(store, tmp_path):
    text = manifest_text().replace("title: Work", f"title: {WORDS}").replace(
        "count: {type: integer}", f"count: {{type: integer, description: {WORDS}}}")
    store.create_collection(manifest_path(), text, why="capture", scaffold=False)
    add(store, "First")
    for number in range(49):
        change(store, f"Number {number}")
    revise(store, WORDS, "Work")
    events, descriptions = forget(store)
    assert not events and [entry.split(":")[0] for entry in descriptions] == ["1"]
    assert WORDS not in held(store.connection)
    verified_everywhere(store, tmp_path)


def test_time_facts_and_sources_of_a_cut_event_are_covered(store):
    source = "Knowledge Base/Sources/count.md"
    (store.root / source).parent.mkdir(parents=True)
    (store.root / source).write_text("---\ntype: source\nexomem_id: 0c9a3f1e-1111-4222-8333-944455556666\n---\n\nCount.\n")
    store.create_collection("Knowledge Base/Records/Lamps/_collection.md", equipment_manifest(LAMPS, "Lamps"),
                            why="declare", scaffold=False)
    key = store.append_record(LAMPS, item={"asset_tag": "L-17", "location": WORDS}, why="capture",
                              sources=(source,), effective_at="2026-03-02")["item_key"]
    for location, at in (("Shelf B", "2026-03-05"), (f"{WORDS} too", "2026-03-03")):
        container, version = store.current_guards(LAMPS, key)
        store.update_record(LAMPS, item_key=key, changes={"location": location}, expected_container_hash=container,
                            expected_item_version=version, why="move", effective_at=at)
    conn = store.connection
    assert WORDS in conn.execute("SELECT value_json FROM timeline_points WHERE value_json IS NOT NULL").fetchone()[0]
    events, _ = forget(store, LAMPS)
    assert len(events) == 2 and WORDS not in held(conn)
    cold(conn, LAMPS)
    for table, change_ in (("timeline_points", "effective_at='2026-03-04'"), ("version_effective", "effective_at='2026-03-01'"),
                           ("item_sources", "source_ref='elsewhere'")):
        conn.execute("SAVEPOINT tamper")
        lifted(conn, table, f"UPDATE {table} SET {change_}")
        with pytest.raises(chain.StoreChainError):
            cold(conn, LAMPS)
        conn.execute("ROLLBACK TO tamper")
    cold(conn, LAMPS)


# --- imported collections ---------------------------------------------------------------------------------------


def cut_original(conn, words):
    """Cut the kept bytes of the imported row's file; they stand outside the numbers of the history."""
    basis = legacy_originals.checkpoint(conn, CID)
    path, raw = legacy_originals.get(conn, CID, "item", KEY)
    assert words.encode() in raw
    conn.execute("DELETE FROM store_meta WHERE key=?", (legacy_originals._key(CID, "item", KEY),))
    legacy_originals.put(conn, CID, "item", KEY, path, raw.replace(words.encode(), LEFT.encode()), basis)
    assert words.encode() not in legacy_originals.get(conn, CID, "item", KEY)[1]


@pytest.mark.parametrize("profile", ["records", "planning"])
def test_an_imported_row_and_its_original_file_are_cut(tmp_path, store, profile):
    values = {"title": "First", **({"kind": "area", "lifecycle": "active"} if profile == "planning" else {})}
    root, path = _items(tmp_path, profile=profile, values=values, body=f"{WORDS}.\n")
    with _capture(tmp_path, root, path) as (audit, captured), store.connection:
        store.connection.execute("BEGIN")
        legacy_import.import_legacy_collection(store.connection, captured, audit=audit, context=CONTEXT)
    change(store, "First", body="Quiet.\n")
    conn = store.connection
    events, _ = forget(store)
    assert len(events) == 1 and WORDS not in held(conn)
    cut_original(conn, WORDS)
    cold(conn)
    assert change(store, "First again")["outcome"] == "committed"
    cold(conn)


def test_the_original_text_of_an_imported_event_is_cut_and_then_guarded(tmp_path, store):
    _import_history(tmp_path, store)
    conn = store.connection
    reason = "invented migration history"
    assert reason in held(conn)
    events, _ = forget(store, old=reason)
    assert len(events) == 3 + 1 and reason not in held(conn)  # The import itself is always named.
    assert store.inspect_collection(CID)["audit"]["status"] == "gap"  # The imported gap, as before the removal.
    conn.execute("SAVEPOINT tamper")
    lifted(conn, "txns", "UPDATE txns SET legacy_event_json=replace(legacy_event_json,?,'other') "
           "WHERE txn_id=1", (LEFT,))
    with pytest.raises(chain.StoreChainError, match="differs from what its removal left"):
        cold(conn)
    conn.execute("ROLLBACK TO tamper")
    conn.execute("RELEASE tamper")
    verified_everywhere(store, tmp_path)


def test_an_imported_collection_exports_after_a_removal(env, capsys):  # noqa: F811
    """The export compares each row with what the store serves, and the kept originals with the checkpoint."""
    root = env
    migrated_and_written(root, capsys)
    reason = "invented migration history"
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writer = CollectionWriter(root, handle)
        guards = writer.current_guards(CID, KEY)
        writer.update_record(CID, item_key=KEY, changes={"count": 5}, body="Quiet.\n", expected_container_hash=guards[0],
                             expected_item_version=guards[1], why="correct")
        for cid, words in ((OTHER, reason), (CID, reason), (CID, "Authored body")):
            assert forget(writer, cid, words)[0]
            cold(handle.connection, cid)
        assert reason not in held(handle.connection) and "Authored body" not in held(handle.connection)
        cut_original(handle.connection, "Authored body")
    stop_writer()
    plan_id = preview_id(root, capsys)
    assert run_export(root, "--plan-id", plan_id, "--why", "return to files") == 0
    assert printed(capsys)["status"] == "exported"
    # File mode reads the row the store held last.
    assert [row["count"] for row in call(root, "record_memory", action="query", collection=WORK)["rows"]
            if row["record_id"] == KEY] == [5]
    for path in ((root / WORK).parent / "Items").iterdir():
        assert "Authored body" not in path.read_text()


# --- a list in parts, and a handle that already proved the past -------------------------------------------------


def test_a_warm_proof_checks_the_cut_once_the_last_part_is_stored_and_not_before(store, monkeypatch):
    """A watermark that passes an open or pending removal would never look at what the cut left."""
    create(store)
    add(store, WORDS, body=f"{WORDS}.\n", why=WORDS)
    for number in range(4):
        change(store, f"Number {number}", why=f"{WORDS} {number}")
    change(store, "Quiet", body="Quiet.\n")
    monkeypatch.setattr(mutation_terminal, "CONTROL_RECEIPT_MAX_IDS", 2)
    conn, warm = store.connection, history.PrefixProofs()
    through = history.verify(conn, CID, proofs=warm)
    events, _ = forget(store)
    assert len(events) == 5  # The last correction names no word: its predecessor's stored number stays.
    original, checked = history.removed_event_number, []
    with monkeypatch.context() as watched:
        watched.setattr(history, "removed_event_number",
                        lambda _conn, txn: checked.append(txn["event_hash"]) or original(_conn, txn))
        watched.setattr(history, "verify_event", lambda _conn, txn, **_options: checked.append(txn["operation"]))
        assert history.verify(conn, CID, proofs=warm) == through + 3
        assert sorted(checked) == sorted([*(event.split(":")[0] for event in events), *[removals.OPERATION] * 3])
        checked.clear()
        assert history.verify(conn, CID, proofs=warm) == through + 3 and checked == []

    # The writer's own handle, which stays warm while the parts go in one after another.
    handle, seen = store.handle.release_cache.history, []
    insert = CollectionWriter._insert_txn

    def inserted(writer, txn, receipt, **options):
        insert(writer, txn, receipt, **options)
        seen.append((receipt["counts"]["part"], handle.collections[CID][0],
                     conn.execute("SELECT verified_through_txn FROM collections").fetchone()[0]))

    store.inspect_collection(CID)
    whole = [f"{key}:{number}" for key, number in numbers(conn, CID)[0].items()][:3]
    monkeypatch.setattr(CollectionWriter, "_insert_txn", inserted)
    name(store, whole)
    assert seen == [(1, through + 3, through + 3), (2, through + 3, through + 3)]
    assert history.verify(conn, CID, proofs=handle) == handle.collections[CID][0] == through + 5


def test_a_warm_proof_refuses_a_finished_removal_whose_cut_does_not_fit(store):
    create(store)
    add(store, WORDS)
    change(store, "Quiet")
    conn, warm = store.connection, history.PrefixProofs()
    history.verify(conn, CID, proofs=warm)
    old = conn.execute("SELECT event_hash FROM txns WHERE operation='append'").fetchone()[0]
    name(store, [f"{old}:{'0' * 64}"])
    for proofs in (warm, history.PrefixProofs()):
        with pytest.raises(chain.StoreChainError, match="differs from what its removal left"):
            history.verify(conn, CID, proofs=proofs)


def test_a_stop_between_two_named_events_leaves_nothing_proven(store, monkeypatch):
    create(store)
    for key, title in ((KEY, "First"), (OTHER, "Second")):
        add(store, title, key, body=f"{WORDS}.\n")
    forget(store)
    conn, proofs, read, original = store.connection, history.PrefixProofs(), [], history.removed_event_number

    class Stopped(Exception):
        pass

    def stop():
        if read:
            raise Stopped

    with monkeypatch.context() as watched:
        watched.setattr(history, "removed_event_number", lambda _conn, txn: read.append(txn) or original(_conn, txn))
        with pytest.raises(Stopped):
            history.verify(conn, CID, proofs=proofs, check=stop)
    assert len(read) == 1 and proofs.collections.get(CID) is None
    assert history.verify(conn, CID, proofs=proofs) == cold(conn)


def test_an_open_list_does_not_count_and_nothing_else_may_follow_it(store, monkeypatch):
    create(store)
    add(store, WORDS, why=WORDS)
    change(store, "Quiet", why=WORDS)
    monkeypatch.setattr(mutation_terminal, "CONTROL_RECEIPT_MAX_IDS", 1)
    conn = store.connection
    insert = CollectionWriter._insert_txn

    class Stopped(Exception):
        pass

    def first_part_only(writer, txn, receipt, **options):
        if receipt.get("counts", {}).get("part") == 2:
            raise Stopped
        insert(writer, txn, receipt, **options)

    through, stored = cold(conn), numbers(conn, CID)[0]
    entries = [f"{key}:{number}" for key, number in stored.items()][:2]
    with store.handle.transaction():
        monkeypatch.setattr(CollectionWriter, "_insert_txn", first_part_only)
        store._publication = views.PublicationBatch(store)
        with pytest.raises(Stopped):
            name(store, entries)
        monkeypatch.setattr(CollectionWriter, "_insert_txn", insert)
        assert cold(conn) == through  # The part is stored, and neither counts nor moves the watermark.
        with pytest.raises(chain.StoreChainError, match="list is not complete"):
            store.record_control_transition("store_reconcile", {CID: {"counts": {}, "ids": {}}}, why="other")
        lifted(conn, "txns", "UPDATE txns SET why=replace(why,?,?)", (WORDS, LEFT))
        with pytest.raises(chain.StoreChainError):
            cold(conn)
        store._publication.close()
        store._publication = None


def test_a_large_collection_with_a_list_past_one_receipt_verifies(store, tmp_path):
    """One read of all named events, however many: a read per event would grow with the list."""
    create(store)
    add(store, "First")
    limit = mutation_terminal.CONTROL_RECEIPT_MAX_IDS
    conn = store.connection
    with store._mutation():
        row, manifest, _ = store._collection(CID)
        for _ in range(limit + 4):
            facts = {"counts": {}, "ids": {}}
            txn = store._txn(row, manifest, "store_reconcile", WORDS, None, None, effects=facts, control=True)
            store._insert_txn(txn, {"_control_receipt": mutation_terminal.CONTROL_RECEIPT_MARKER, "receipt_version": 1,
                                    "operation": "store_reconcile", "collection_id": CID,
                                    "transition_id": txn["transition_id"], "commit_seq": txn["commit_seq"],
                                    **facts, "outcome": "committed"})
    events, _ = forget(store)
    assert len(events) == limit + 4
    parts = [json.loads(receipt)["counts"] for receipt, in conn.execute(
        "SELECT receipt_json FROM txns WHERE operation=? ORDER BY txn_id", (removals.OPERATION,))]
    assert parts == [{"format": 1, "part": part, "parts": 2} for part in (1, 2)]
    statements = []
    conn.set_trace_callback(statements.append)
    cold(conn)
    conn.set_trace_callback(None)
    assert sum("AND event_hash IN" in statement for statement in statements) == 1
    verified_everywhere(store, tmp_path)


def test_a_store_without_a_removal_pays_no_query_for_the_check(store):
    create(store)
    add(store, "First")
    proofs, statements = history.PrefixProofs(), []
    history.verify(store.connection, CID, proofs=proofs)
    store.connection.set_trace_callback(statements.append)
    history.verify(store.connection, CID, proofs=proofs)
    assert len(statements) == 7 and not any("json_each" in statement for statement in statements)
    statements.clear()
    cold(store.connection)
    store.connection.set_trace_callback(None)
    assert not any("receipt_json FROM txns" in statement or "event_hash IN" in statement for statement in statements)


# --- what it refuses --------------------------------------------------------------------------------------------


@pytest.fixture
def forgotten(store):
    """A row, its correction and two removals from the first event, with an earlier description cut too."""
    text = manifest_text().replace("title: Work", f"title: {WORDS}")
    store.create_collection(manifest_path(), text, why="capture", scaffold=False)
    add(store, "First", body=f"{WORDS}. {KEPT}.\n", why=KEPT)
    change(store, "First", body="Quiet.\n")
    revise(store, WORDS, "Work")
    forget(store)
    forget(store, old=KEPT)
    cold(store.connection)
    return store


@pytest.mark.parametrize("profile,tool", [("records", "record_memory"), ("planning", "plan_memory")])
def test_who_inspects_a_collection_is_told_what_its_history_no_longer_proves(store, profile, tool):
    create(store, profile=profile)
    add(store, WORDS)
    change(store, "Quiet")

    def inspected():
        with preview_store(store.root, store.handle):
            return call(store.root, tool, action="inspect", collection=manifest_path(profile))["audit"]

    assert inspected() == {"status": "ok", "gaps": []}
    forget(store)
    assert inspected() == {"status": "ok", "gaps": [], "words_removed": {
        "changes": 1, "descriptions": 0,
        "meaning": "Words were removed on request from 1 change in this history. It can still be read and checked, "
                   "but it no longer proves that these are as they were first saved."}}


def test_no_other_words_pass_for_what_a_history_no_longer_proves():
    said = record_governance.words_removed(2, 1)
    assert "2 changes and 1 description" in said["meaning"]
    audit = {"status": "ok", "gaps": [], "words_removed": said}
    assert planning._valid_inspection_audit(audit)
    for wrong in ({"changes": 2}, {**said, "changes": "2"}, {**said, "changes": True}, {**said, "changes": 3}, {**said, "changes": -1},
                  {**said, "meaning": WORDS}, {**said, "words": 1}, {**said, "changes": 0, "descriptions": 0}, None):
        assert not planning._valid_inspection_audit({**audit, "words_removed": wrong})
        assert not record_governance.valid_words_removed(wrong)


@pytest.mark.parametrize("table,statement", [
    ("item_versions", "UPDATE item_versions SET body='other' WHERE row_version=1"),
    ("item_versions", f"UPDATE item_versions SET body='{WORDS}. {KEPT}.\n' WHERE row_version=1"),
    ("txns", "UPDATE txns SET why='other' WHERE operation='append'"),
    ("txns", "UPDATE txns SET why='other' WHERE operation='update'"),
    ("item_versions", "UPDATE item_versions SET body='other' WHERE row_version=2"),
    ("collection_manifests", "UPDATE collection_manifests SET manifest_text=manifest_text||'other' WHERE manifest_version=1"),
    ("collection_manifests", "UPDATE collection_manifests SET schema_json=replace(schema_json,'count','other') WHERE manifest_version=1"),
], ids=["named-version", "words-put-back", "named-event", "other-event", "other-version", "named-text", "named-fields"])
def test_a_change_that_no_removal_stands_behind_is_refused(forgotten, table, statement):
    conn, warm = forgotten.connection, history.PrefixProofs()
    lifted(conn, table, statement)
    # A mark beside the chain is not a removal.
    conn.execute("INSERT INTO store_meta(key,value) VALUES('removed_events','all')")
    for proofs in (warm, forgotten.handle.release_cache.history):
        forgotten.handle.release_cache.check()
        with pytest.raises(chain.StoreChainError):
            history.verify(conn, CID, proofs=proofs)


def test_an_earlier_description_changed_without_a_removal_is_refused(store):
    create(store)
    add(store, "First")
    revise(store, "title: Work", "title: Rows")
    cold(store.connection)
    lifted(store.connection, "collection_manifests",
           "UPDATE collection_manifests SET manifest_text=replace(manifest_text,'title: Work','title: Else') WHERE manifest_version=1")
    ownership.declarations(store.root, store.connection)  # The current description is whole.
    with pytest.raises(chain.StoreChainError, match="description differs from its stored number"):
        cold(store.connection)


def test_a_removal_that_was_taken_out_or_rewritten_is_refused(forgotten):
    conn = forgotten.connection
    newest, receipt = conn.execute("SELECT txn_id,receipt_json FROM txns ORDER BY txn_id DESC").fetchone()
    entry = json.loads(receipt)["ids"][removals.EVENTS][0]
    conn.execute("SAVEPOINT tamper")
    lifted(conn, "txns", "UPDATE txns SET receipt_json=replace(receipt_json,?,?) WHERE txn_id=?",
           (entry[-64:], "0" * 64, newest))
    with pytest.raises(chain.StoreChainError):
        cold(conn)
    conn.execute("ROLLBACK TO tamper")
    # Even with the heads put back in order, the older removal's number does not fit what is stored.
    delete = conn.execute("SELECT sql FROM sqlite_master WHERE name='txns_append_only_delete'").fetchone()[0]
    conn.execute("DROP TRIGGER txns_append_only_delete")
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("DELETE FROM txns WHERE txn_id=?", (newest,))
    conn.execute(delete)
    seq, head = conn.execute("SELECT commit_seq,store_head_hash FROM txns ORDER BY commit_seq DESC").fetchone()
    conn.execute("UPDATE store_meta SET value=? WHERE key=?", (str(seq), schema.META_COMMIT_SEQ))
    conn.execute("UPDATE store_meta SET value=? WHERE key=?", (head, schema.META_STORE_HEAD_HASH))
    chain.verify_store_chain(conn)
    with pytest.raises(chain.StoreChainError, match="differs from what its removal left"):
        cold(conn)


def test_a_removal_may_name_only_an_earlier_event_or_description_of_its_own_collection(forgotten):
    conn = forgotten.connection
    other = "5db90f18-70df-4e41-986e-2d7d7db1caca"
    forgotten.create_collection("Knowledge Base/Records/Other/_collection.md",
                                manifest_text().replace(CID, other), why="capture", scaffold=False)
    foreign = conn.execute("SELECT event_hash FROM txns WHERE collection_id=?", (other,)).fetchone()[0]
    removal = conn.execute("SELECT event_hash FROM txns WHERE operation=?", (removals.OPERATION,)).fetchone()[0]
    fitting = conn.execute("SELECT event_hash FROM txns WHERE operation='update'").fetchone()[0]
    fitting = f"{fitting}:{numbers(conn, CID)[0][fitting]}"
    zero = "0" * 64
    current = "2:" + conn.execute("SELECT manifest_hash FROM collection_manifests WHERE collection_id=? "
                                  "AND manifest_version=2", (CID,)).fetchone()[0]
    for arguments, reason in (
            (dict(events=[f"{zero}:{zero}"]), "names no earlier event"),
            (dict(events=[f"{foreign}:{zero}"]), "names no earlier event"),
            (dict(events=[f"{removal}:{zero}"]), "names a removal"),
            (dict(events=[fitting, fitting]), "names one entry twice"),
            (dict(events=[fitting], form=2), "format that this release cannot check"),
            (dict(events=[fitting], only_words=5), "says something that this release cannot check"),
            (dict(descriptions=[f"9:{zero}:{zero}"]), "names no earlier description"),
            (dict(descriptions=[f"2:{zero}:{zero}"]), "differs from what its removal left"),
            (dict(descriptions=[f"{current}:{zero}"]), "differs from what its removal left")):
        with pytest.raises(chain.StoreChainError, match=reason), forgotten._mutation():
            name(forgotten, **arguments)
            cold(conn)
        cold(conn)
    name(forgotten, [fitting])
    cold(conn)


def forged(conn, operation, effects, event_hash=None):
    """Append a control event past the writer, with every head in order, as a person who holds the file can."""
    sequence, head = chain.recorded_head(conn)
    txn = dict(next(iter(history.transactions(conn, CID))))
    txn.update(txn_id=txn["txn_id"] + 1, transition_id=f"{sequence:024x}", operation=operation, profile_operation=None,
               generation_before=txn["generation_after"], prev_event_hash=conn.execute("SELECT audit_head FROM collections").fetchone()[0],
               request_id=None, request_hash=None, event_version=1, timeline_version=None, commit_seq=sequence + 1,
               receipt_json=json.dumps({"operation": operation, **effects}))
    txn["event_hash"] = event_hash or tokens.event_hash(history._event_material(conn, txn), version=1)
    txn["store_head_hash"] = tokens.store_head_hash(head, sequence + 1, txn["event_hash"])
    conn.execute(f"INSERT INTO txns({','.join(txn)}) VALUES({','.join('?' * len(txn))})", tuple(txn.values()))
    for key, value in ((schema.META_COMMIT_SEQ, str(sequence + 1)), (schema.META_STORE_HEAD_HASH, txn["store_head_hash"])):
        conn.execute("UPDATE store_meta SET value=? WHERE key=?", (value, key))
    return txn


def test_a_removal_that_names_a_second_event_of_the_same_number_does_not_hide_the_first(store):
    """The database keeps stored numbers in no unique index, so a removal could name the copy and free the original."""
    create(store)
    add(store, "Paid 100")
    change(store, "Paid")
    conn = store.connection
    old = conn.execute("SELECT event_hash FROM txns WHERE operation='append'").fetchone()[0]
    copy = forged(conn, "store_reconcile", {"counts": {}, "ids": {}}, event_hash=old)
    forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
        removals.EVENTS: [f"{old}:{history.removed_event_number(conn, copy)}"]}})
    chain.verify_store_chain(conn)
    lifted(conn, "item_versions", "UPDATE item_versions SET values_json=replace(values_json,'100','999') WHERE row_version=1")
    with pytest.raises(chain.StoreChainError, match="two events hold one stored number"):
        cold(conn)


def wrote(store, tmp_path, operation):
    """A store whose newest event of ``operation`` wrote a version, a description or a source."""
    if operation == "legacy_import":
        root, path = _items(tmp_path, profile="records", values={"title": "First"}, body="Quiet.\n")
        with _capture(tmp_path, root, path) as (audit, captured), store.connection:
            store.connection.execute("BEGIN")
            legacy_import.import_legacy_collection(store.connection, captured, audit=audit, context=CONTEXT)
        return store.connection
    create(store)
    source = "Knowledge Base/Sources/count.md"
    (store.root / source).parent.mkdir(parents=True)
    (store.root / source).write_text("---\ntype: source\nexomem_id: 0c9a3f1e-1111-4222-8333-944455556666\n---\n\nCount.\n")
    add(store, "First", sources=(source,))
    if operation == "update":
        change(store, "Quiet")
    if operation == "bulk_upsert":
        written = store.bulk_upsert_records(CID, rows=[{"item": {"title": "Second"}}, {"item": {"title": "Third"}}], why="capture", source=source,
                                  expected_container_hash=store.current_guards(CID)[0])
        assert written["committed"], written["rows"]
    if operation == "revise":
        text = store.connection.execute("SELECT manifest_text FROM collection_manifests").fetchone()[0]
        revise(store, text, text + "\nQuiet.\n")
    return store.connection


@pytest.mark.parametrize("operation,table,change,reason", [
    ("append", "txns", "operation='store_reconcile'", "reads a stored version"),
    ("append", "txns", "operation='rebaseline'", "reads a stored version"),
    ("update", "audit_effects", None, "reads a stored version"),
    ("bulk_upsert", "audit_effects", None, "reads a stored version"),
    ("bulk_upsert", "txns", "operation='append'", "several effects"),
    ("legacy_import", "txns", "legacy_event_json='{}'", "reads a stored version"),
    ("revise", "txns", "manifest_version_after=1", "reads a stored description"),
    ("append", "txns", "event_version=1", "reads a stored source"),
])
def test_a_removal_does_not_free_what_an_event_wrote_by_giving_it_another_form(
        store, tmp_path, operation, table, change, reason):
    """A number made for the changed form fits it, so the rest of what the event wrote would be proven by nothing."""
    conn = wrote(store, tmp_path, operation)
    txn = dict(next(history._rows(conn.execute(
        "SELECT * FROM txns WHERE operation=? ORDER BY txn_id DESC LIMIT 1", (operation,)))))
    cold(conn)
    if change is None:
        conn.execute("PRAGMA foreign_keys=OFF")
        last = conn.execute("SELECT max(ordinal) FROM audit_effects WHERE txn_id=?", (txn["txn_id"],)).fetchone()[0]
        for name_, one, ordinal in (("version_source_bindings", "auth_txn_id", "auth_effect_ordinal"), (table, "txn_id", "ordinal")):
            lifted(conn, name_, f"DELETE FROM {name_} WHERE {one}=? AND {ordinal}=?", (txn["txn_id"], last), verb="DELETE")
    else:
        if "operation='" in change and operation == "append":
            facts = ("counts", "ids", "acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash")
            lifted(conn, table, "UPDATE txns SET receipt_json=? WHERE txn_id=?",
                   (json.dumps(dict.fromkeys(facts, {})), txn["txn_id"]))
        lifted(conn, table, f"UPDATE txns SET {change} WHERE txn_id=?", (txn["txn_id"],))
    txn = dict(next(history._rows(conn.execute("SELECT * FROM txns WHERE txn_id=?", (txn["txn_id"],)))))
    with pytest.MonkeyPatch.context() as trusting:
        # The person who holds the file computes the number with a checker of their own.
        trusting.setattr(history, "_fail", lambda *_: None)
        number = history.removed_event_number(conn, txn)
    forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
        removals.EVENTS: [f"{txn['event_hash']}:{number}"]}})
    chain.verify_store_chain(conn)
    with pytest.raises(chain.StoreChainError, match=reason):
        cold(conn)


def test_a_version_moved_under_the_import_is_not_free(store, tmp_path):
    """The number of an import covers none of its versions, so what is moved under it would be proven by nothing.

    A removal that names both leaves an append without its row, and that is not the form of an append.
    """
    conn = wrote(store, tmp_path, "legacy_import")
    add(store, "Paid 100", key="6f1c2f0e-3f43-4a0c-9d52-1f3a0f6f7b11")
    txn = dict(next(history._rows(conn.execute("SELECT * FROM txns WHERE operation='append'"))))
    checkpoint, = conn.execute("SELECT txn_id FROM txns WHERE operation='legacy_import' AND legacy_event_json IS NULL").fetchone()
    old, = conn.execute("SELECT event_hash FROM txns WHERE txn_id=?", (checkpoint,)).fetchone()
    cold(conn)
    conn.execute("PRAGMA foreign_keys=OFF")
    for table, one in (("version_source_bindings", "auth_txn_id"), ("audit_effects", "txn_id")):
        lifted(conn, table, f"DELETE FROM {table} WHERE {one}=?", (txn["txn_id"],), verb="DELETE")
    lifted(conn, "item_versions", "UPDATE item_versions SET txn_id=? WHERE txn_id=?", (checkpoint, txn["txn_id"]))
    lifted(conn, "version_identity", "UPDATE version_identity SET txn_id=? WHERE txn_id=?", (checkpoint, txn["txn_id"]))
    conn.execute("SAVEPOINT before")
    forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
        removals.EVENTS: [f"{txn['event_hash']}:{history.removed_event_number(conn, txn)}"]}})
    chain.verify_store_chain(conn)
    with pytest.raises(chain.StoreChainError, match="reads a stored version"):
        cold(conn)
    conn.execute("ROLLBACK TO before")
    imported = dict(next(history._rows(conn.execute("SELECT * FROM txns WHERE txn_id=?", (checkpoint,)))))
    forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {removals.EVENTS: [
        f"{txn['event_hash']}:{history.removed_event_number(conn, txn)}",
        f"{old}:{history.removed_event_number(conn, imported)}"]}})
    with pytest.raises(chain.StoreChainError, match="other effects than an event of its form"):
        cold(conn)


@pytest.mark.parametrize("operation", ["store_reconcile", "rebaseline"])
@pytest.mark.parametrize("effect,back,reason", [
    ("kept", False, "reads a retraction"), ("gone", False, "reads a retraction"), ("gone", True, "reads a retraction"),
    ("moved", False, "reads a stored effect"),
])
def test_a_retraction_cannot_be_given_another_form(store, operation, effect, back, reason):
    """The number of a control event reads no effect, so the history would no longer say who took the row out."""
    create(store, "summary")
    add(store, "First")
    add(store, "Second", key="6f1c2f0e-3f43-4a0c-9d52-1f3a0f6f7b11")
    retract(store)
    if back:
        add(store, "First")
    conn = store.connection
    row = "SELECT * FROM txns WHERE operation='retract' ORDER BY txn_id LIMIT 1"
    if effect == "moved":
        # The first retraction stays whole, and a second one takes the form of a control event with its effect.
        retract(store, key="6f1c2f0e-3f43-4a0c-9d52-1f3a0f6f7b11")
        row = row.replace("txn_id LIMIT", "txn_id DESC LIMIT")
        first, = conn.execute("SELECT min(txn_id) FROM txns WHERE operation='retract'").fetchone()
        conn.execute("UPDATE item_rows SET retracted_txn=NULL WHERE retracted_txn<>?", (first,))
    txn = dict(next(history._rows(conn.execute(row))))
    cold(conn)
    conn.execute("PRAGMA foreign_keys=OFF")
    if effect == "gone":
        lifted(conn, "audit_effects", "DELETE FROM audit_effects WHERE txn_id=?", (txn["txn_id"],), verb="DELETE")
    facts = ("counts", "ids", "acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash")
    lifted(conn, "txns", "UPDATE txns SET operation=?,receipt_json=? WHERE txn_id=?",
           (operation, json.dumps(dict.fromkeys(facts, {})), txn["txn_id"]))
    txn = dict(next(history._rows(conn.execute("SELECT * FROM txns WHERE txn_id=?", (txn["txn_id"],)))))
    forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
        removals.EVENTS: [f"{txn['event_hash']}:{history.removed_event_number(conn, txn)}"]}})
    chain.verify_store_chain(conn)
    with pytest.raises(chain.StoreChainError, match=reason):
        cold(conn)


@pytest.mark.parametrize("named", [False, True])
def test_a_second_effect_on_an_event_of_one_row_is_refused(store, named):
    """The number of such an event reads its first effect, so a version moved under it would be proven by nothing."""
    create(store)
    add(store, "First")
    add(store, "Paid 100", key="6f1c2f0e-3f43-4a0c-9d52-1f3a0f6f7b11")
    conn = store.connection
    first, second = (dict(row) for row in history._rows(conn.execute(
        "SELECT * FROM txns WHERE operation='append' ORDER BY txn_id")))
    conn.execute("PRAGMA foreign_keys=OFF")
    lifted(conn, "audit_effects", "UPDATE audit_effects SET txn_id=?,ordinal=1 WHERE txn_id=?", (first["txn_id"], second["txn_id"]))
    for table in ("item_versions", "version_identity"):
        lifted(conn, table, f"UPDATE {table} SET txn_id=? WHERE txn_id=?", (first["txn_id"], second["txn_id"]))
    if named:
        forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
            removals.EVENTS: [f"{second['event_hash']}:{history.removed_event_number(conn, second)}"]}})
    with pytest.raises(chain.StoreChainError, match="several effects"):
        cold(conn)


def test_a_removal_cannot_name_an_event_that_follows_it(store):
    """A list written ahead would excuse a change made after it."""
    create(store)
    add(store, "First")
    change(store, "Second")
    conn = store.connection
    later, number = conn.execute("SELECT event_hash FROM txns WHERE operation='update'").fetchone()[0], "0" * 64
    named = removals.Removed(events={later: removals.Named(later, number, before=3, commit_seq=3)})
    with pytest.raises(chain.StoreChainError, match="names no earlier event"):
        history._verify_removed(conn, CID, named)
    named = removals.Removed(descriptions={1: removals.Named(later, number, before=1, commit_seq=1)})
    with pytest.raises(chain.StoreChainError, match="names no earlier description"):
        history._verify_removed(conn, CID, named)


# --- every kind of event ----------------------------------------------------------------------------------------


#: Where a collection can start, and the kinds of event that `lived` then writes: the operation, and whether the event
#: brings a description.
KINDS = {
    "json": {("create", True), ("append", False), ("update", False), ("bulk_upsert", False), ("view_edit", False),
             ("view_edit", True), ("revise", True)},
    "summary": {("create", True), ("append", False), ("update", False), ("bulk_upsert", False), ("retract", False)},
    "planning": {("create", True), ("append", False), ("revise", True), ("view_move", False), ("update", False),
                 ("triage", False)},
    "log": {("create", True), ("append", False), ("view_frame_edit", False), ("view_edit", False)},
    "imported": {("legacy_import", False), ("legacy_import", True), ("rebaseline", False), ("append", False),
                 ("update", False), ("bulk_upsert", False)},
}
KINDS[typed_storage.TYPED_V1] = KINDS[typed_storage.TYPED_V2] = KINDS["json"]
EARLIER = "Mira paints"  # In versions that a later one replaces.


def lived(store, tmp_path, start):
    """Let a collection live through every operation that `start` can have, `WORDS` in each reason; yields after each."""
    if start == "imported":
        _import_history(tmp_path, store)
        yield
        seen = store.inspect_collection(CID)
        store.rebaseline_collection(CID, **seen["lifecycle_guards"], acknowledged_gap_codes=seen["audit"]["gaps"], why=WORDS)
        yield
        yield from _rows_written(store)
    elif start == "planning":
        items = "Knowledge Base/Planning/Work/Items"
        create(store, profile="planning")
        yield
        add(store, "First", body=f"{EARLIER}. See [[{items}/{KEY}]].\n", why=WORDS)
        yield
        revise(store, "storage:\n", "item_filename:\n  version: 1\n  fields: [title]\nstorage:\n")
        store.reconcile_views()
        yield
        plan = store.preview_filenames(CID)
        store.apply_filenames(CID, plan_id=plan["plan_id"], source_snapshot=plan["source_snapshot"], why=WORDS)
        yield
        container, version = store.current_guards(CID, KEY)
        store.update_record(CID, item_key=KEY, changes={"priority": "high"}, body="Quiet.\n", operation="triage", why=WORDS,
                            expected_container_hash=container, expected_item_version=version)
        yield
    elif start == "log":
        store.create_collection(manifest_path(), log_manifest_text(), why="capture", scaffold=False)
        yield
        written = store.append_record(CID, item={"title": EARLIER, "details": []}, item_key=KEY, why=WORDS)
        path = store.root / written["affected_paths"][0]
        store.reconcile_views()
        yield
        path.write_bytes(b"Written by hand.\n" + path.read_bytes().replace(EARLIER.encode(), b"Quiet"))
        passes(store, 0.0, edit_back.SETTLE_SECONDS)
        yield
    else:
        create(store, start)
        yield
        yield from _rows_written(store)
        add(store, "First", why=WORDS)
        yield
        if start == "summary":
            while store.migrate_typed_encoding(CID) != "ready":
                pass
            for back in (True, False):
                retract(store)
                yield
                if back:
                    add(store, "First", why=WORDS)
                    yield
            return
        row = store.root / store.connection.execute("SELECT view_path FROM items WHERE item_key=?", (KEY,)).fetchone()[0]
        for path, old, new in ((row, "title: First", "title: By hand"),
                               (store.root / manifest_path(), "title: Work", "title: Work by hand")):
            store.reconcile_views()
            path.write_text(path.read_text().replace(old, new))
            passes(store, 0.0, edit_back.SETTLE_SECONDS)
            yield
        revise(store, "title: Work by hand", "title: Work")
        yield


def _rows_written(store):
    """The writes of rows that every collection of records has, with sources and stated times."""
    folder = store.root / "Knowledge Base/Sources"
    folder.mkdir(parents=True, exist_ok=True)
    for number, named in enumerate(("count", "names")):
        (folder / f"{named}.md").write_text(
            f"---\ntype: source\nexomem_id: 0c9a3f1e-1111-4222-8333-94445555666{number}\n---\n\nText.\n")
    sources = tuple(f"Knowledge Base/Sources/{named}.md" for named in ("count", "names"))
    key = add(store, "Second", None, body=f"{EARLIER}.\n", why=WORDS, sources=sources, effective_at="2026-03-02")["item_key"]
    yield
    for count, at in ((5, "2026-03-05"), (3, "2026-03-03")):  # The last one states what was true before.
        container, version = store.current_guards(CID, key)
        store.update_record(CID, item_key=key, changes={"count": count}, body="Quiet.\n", why=WORDS, effective_at=at,
                            expected_container_hash=container, expected_item_version=version)
        yield
    written = store.bulk_upsert_records(CID, rows=[{"item": {"title": "Second", "count": 2}}, {"item": {"title": "Third"}}],
                                        why=WORDS, source=sources[0], expected_container_hash=store.current_guards(CID)[0])
    assert written["committed"], written["rows"]
    yield


def kinds(conn):
    return {(operation, bool(described)) for operation, described in conn.execute(
        "SELECT operation,manifest_version_before IS NOT manifest_version_after FROM txns WHERE operation<>?",
        (removals.OPERATION,))} - {(operation, False) for operation in mutation_terminal.CONTROL_OPERATIONS}


@pytest.fixture
def views_released(monkeypatch):
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.COLLECTION_VIEWS_V1})


def test_every_kind_of_event_has_a_form():
    """An event of a kind that is not listed is refused once a removal names it."""
    assert {(operation, False) for operation in mutation_terminal.CONTROL_OPERATIONS}.union(*KINDS.values()) == set(history._FORMS)


@pytest.mark.parametrize("start", KINDS)
def test_an_honest_removal_over_every_operation_verifies(store, tmp_path, views_released, start):
    """The check runs at every start of a memory, so a wrong refusal would lock the person out of it."""
    conn = store.connection
    for _ in lived(store, tmp_path, start):
        forget(store)
        name(store, *([f"{old}:{new}" for old, new in now.items()] for now in numbers(conn, CID)))
        cold(conn)
    for operation in sorted(mutation_terminal.CONTROL_OPERATIONS - {removals.OPERATION}):
        store.record_control_transition(operation, {CID: {"counts": {}, "ids": {}}}, why=WORDS)
    forget(store)
    events, _ = forget(store, old=EARLIER)
    assert start == "imported" or events
    name(store, *([f"{old}:{new}" for old, new in now.items()] for now in numbers(conn, CID)))
    assert kinds(conn) == KINDS[start]
    assert not {words for words in (WORDS, EARLIER) if words in held(conn)}
    verified_everywhere(store, tmp_path, item={"title": "A later row", "details": []} if start == "log" else None)


#: Read by the check, but not a part of any event.
SETTINGS = {"collections", "json_each", "store_meta", "typed_encoding_mappings"}
#: The words, times and sources that a removal replaces.
REPLACED = {
    "collection_manifests": "manifest_hash manifest_text",
    "item_sources": "source_ref",
    "item_versions": "body values_json",
    "timeline_points": "effective_at value_json",
    "txns": "why",
    "typed versions": "body value",
    "version_effective": "effective_at",
    "version_source_bindings": "canonical_ref",
}
#: What only the first number of an event proved. Nobody can make that number again once a removal has replaced a word
#: that it was made of, so the removal takes this from the store as it is, and proves it from there on.
FIRST_NUMBER = {
    "audit_effects": "dependency_current_complete dependency_prior_complete",
    "item_rows": "item_key",
    "item_sources": "add drop row_id row_version",
    "timeline_points": "corrects_txn drop field_path placement txn_id",
    "txns": "committed_at request_hash",
    "version_source_bindings": "add auth_txn_id dep_epoch dep_operation drop",
}
#: What the check accepts changed in a store without a removal too.
UNPROVEN = {
    "audit_effects": "dependency_current_complete dependency_prior_complete effect_label source_ref",
    "collection_manifests": "governance_json natural_key_json schema_json",
    "item_rows": "body created_txn encoding governance_json natural_key updated_txn values_json view_path",
    "item_sources": "ordinal",
    "item_versions": "add payload_hash txn_id",
    "txns": "actor profile_operation receipt_json request_hash request_id",
    "typed versions": "add",
    "version_identity": "encoding payload_generation",
}


def other(value):
    """Another value of the same kind: its first letter or digit is a different one."""
    if value is None:
        return 1
    if not isinstance(value, str):
        return value + 1 if isinstance(value, int) else value + b"x"
    at = next((found.start() for found in re.finditer("[0-9a-z]", value)), len(value))
    return value[:at] + ("1" if value[at:at + 1] == "0" else "0") + value[at + 1:]


def rows_of_each_kind(conn, table):
    """One row of the table for each kind of event that it can belong to."""
    names = [column[1] for column in conn.execute(f"PRAGMA table_info({table})")]
    event = next((f"x.{named}" for named in ("auth_txn_id", "txn_id") if named in names),
                 "(SELECT v.txn_id FROM version_identity v WHERE v.row_id=x.row_id AND v.row_version=x.row_version)")
    if table == "item_rows":
        event = f"coalesce(x.retracted_txn,{event})"
    found = {}
    for *kind, row in ((*row[:3], row[3:]) for row in conn.execute(
            "SELECT t.operation,t.event_version,t.manifest_version_before IS t.manifest_version_after,x.* "
            f"FROM {table} x JOIN txns t ON t.txn_id={event} WHERE t.operation<>?", (removals.OPERATION,))):
        found.setdefault(tuple(kind), dict(zip(names, row, strict=True)))
    return list(found.values())


def edits(conn, table):
    """Each single change of one row of each kind of event: what it changes, the statement and its parameters."""
    columns = conn.execute(f"PRAGMA table_info({table})").fetchall()
    keys = [column[1] for column in columns if column[5]]
    unique = [keys, *([part[2] for part in conn.execute(f"PRAGMA index_info({index[1]!r})")]
                      for index in conn.execute(f"PRAGMA index_list({table})").fetchall() if index[2])]
    events = [row["txn_id"] for row in rows_of_each_kind(conn, "txns")]
    where = " AND ".join(f"{key}=?" for key in keys)
    for row in rows_of_each_kind(conn, table):
        at = [row[key] for key in keys]
        yield "drop", f"DELETE FROM {table} WHERE {where}", at
        added = dict(row)
        for names in unique:
            if None not in names and all(added[named] == row[named] for named in names):
                last = names[-1]
                added[last] = other(row[last]) if isinstance(row[last], str) else conn.execute(
                    f"SELECT max({last})+1 FROM {table}").fetchone()[0]
        yield "add", f"INSERT INTO {table} VALUES ({','.join('?' * len(row))})", list(added.values())
        for column, value in row.items():
            values = {other(value), None, *([0] if isinstance(value, int) else []),
                      *(events if column in ("txn_id", "auth_txn_id") else [])}
            for changed in values - {value}:
                yield column, f"UPDATE {table} SET {column}=? WHERE {where}", [changed, *at]


def accepted(conn):
    try:
        cold(conn)
    except (chain.StoreChainError, typed_storage.TypedStorageError):
        return False
    return True


def forged_removal(conn, txns, descriptions=()):
    """A removal by a person who holds the file and a checker of their own: it names these events as they are now."""
    with pytest.MonkeyPatch.context() as trusting:
        trusting.setattr(history, "_fail", lambda *_: None)
        forged(conn, removals.OPERATION, {"counts": {"format": removals.FORMAT}, "ids": {
            removals.EVENTS: [f"{txn['event_hash']}:{history.removed_event_number(conn, txn)}" for txn in txns],
            removals.DESCRIPTIONS: [f"{version}:{stored}:{history.removed_description_number(conn, CID, version)}"
                                    for version, stored in descriptions]}})


def everything(conn):
    forged_removal(conn, list(history.transactions(conn, CID)), conn.execute(
        "SELECT manifest_version,manifest_hash FROM collection_manifests WHERE collection_id=?", (CID,)).fetchall())


def unguarded(conn):
    for trigger, *_ in triggers(conn):
        conn.execute(f'DROP TRIGGER "{trigger}"')
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.execute("PRAGMA ignore_check_constraints=ON")
    conn.execute("SAVEPOINT whole")


@pytest.mark.parametrize("start", ["json", typed_storage.TYPED_V2, "summary", "planning", "log", "imported"])
def test_a_removal_frees_nothing_but_what_it_replaces(store, tmp_path, views_released, start):
    """Every table and column that the check reads, beside a removal that names every event and description.

    The columns come from the schema, so a later one that no number covers fails here until somebody says what it is.
    """
    conn = store.connection
    for _ in lived(store, tmp_path, start):
        pass
    unguarded(conn)
    everything(conn)
    read = set()
    conn.set_authorizer(lambda action, table, *_: (
        action == sqlite3.SQLITE_READ and table != "sqlite_master" and read.add(table)) or sqlite3.SQLITE_OK)
    cold(conn)
    conn.set_authorizer(None)
    assert read <= {*UNPROVEN, *FIRST_NUMBER, *REPLACED, *SETTINGS} | {table for table in read if table.startswith("tv_")}

    def tried(edit, before=lambda conn: None, after=lambda conn: None):
        """Whether the check accepts the edit; the database, or a number that nobody can make, refuses it as well."""
        conn.execute("ROLLBACK TO whole")
        before(conn)
        try:
            conn.execute(*edit)
            after(conn)
        except (sqlite3.IntegrityError, typed_storage.TypedStorageError, TypeError, ValueError):
            return False
        return accepted(conn)

    conn.execute("ROLLBACK TO whole")
    unproven, freed, taken = set(), set(), set()
    for table in read - SETTINGS:
        for what, *edit in list(edits(conn, table)):
            place = ("typed versions", re.sub("^v[0-9]+$", "value", what)) if table.startswith("tv_") else (table, what)
            first, later = tried(edit, before=everything), tried(edit, after=everything)
            if (first or later) and tried(edit):
                unproven.add(place)
            elif first:
                freed.add(place)
            elif later:
                taken.add(place)

    def listed(*lists):
        return {(table, what) for known in lists for table, names in known.items() for what in names.split()}

    unlisted = unproven - listed(UNPROVEN) | taken - listed(REPLACED, FIRST_NUMBER)
    assert (freed, unlisted) == (set(), set())


@pytest.mark.parametrize("operation", ["append", "bulk_upsert"])
@pytest.mark.parametrize("row,reason", [("kept", "a stored row is without its versions"),
                                        ("gone", "other effects than an event of its form")])
def test_a_removal_does_not_empty_an_event(store, tmp_path, operation, row, reason):
    """The number of what is left fits an event that has lost its rows, so its form must say that it wrote some."""
    conn = wrote(store, tmp_path, operation)
    txn = dict(next(history._rows(conn.execute("SELECT * FROM txns WHERE operation=?", (operation,)))))
    unguarded(conn)
    for table in ("version_source_bindings", "item_sources", "item_versions", "version_identity", *(["item_rows"] if row == "gone" else [])):
        conn.execute(f"DELETE FROM {table} WHERE row_id IN (SELECT row_id FROM audit_effects WHERE txn_id=?)", (txn["txn_id"],))
    conn.execute("DELETE FROM audit_effects WHERE txn_id=?", (txn["txn_id"],))
    forged_removal(conn, [txn])
    with pytest.raises(chain.StoreChainError, match=reason):
        cold(conn)


@pytest.mark.parametrize("statement,reason", [
    ("UPDATE txns SET event_version=3 WHERE operation='append'", "another version than its effects"),
    ("UPDATE audit_effects SET ordinal=7", "other effects than an event of its form"),
])
def test_what_no_number_covers_is_compared_in_a_named_event(store, statement, reason):
    create(store)
    add(store, "First")
    conn = store.connection
    unguarded(conn)
    conn.execute(statement)
    everything(conn)
    with pytest.raises(chain.StoreChainError, match=reason):
        cold(conn)


@pytest.mark.parametrize("written,edit", [
    ("update", "UPDATE audit_effects SET version_before=1 WHERE txn_id=?"),
    ("update", "DELETE FROM audit_effects WHERE txn_id=?"),
    ("append", "DELETE FROM version_source_bindings WHERE auth_txn_id=?"),
])
def test_an_event_given_any_other_operation_frees_no_effect_and_no_source(store, tmp_path, written, edit):
    """An operation whose number reads no effects would leave them to anybody who holds the file."""
    conn = wrote(store, tmp_path, written)
    if written == "update":
        change(store, "Paid 300")
    unguarded(conn)
    for operation, form in history._FORMS.items():
        conn.execute("ROLLBACK TO whole")
        txn = dict(next(history._rows(conn.execute("SELECT * FROM txns ORDER BY txn_id DESC LIMIT 1"))))
        receipt = {**dict.fromkeys(("counts", "ids", "acknowledged_gap_codes", "gap_fingerprint", "checkpoint_snapshot_hash"), {}),
                   **txn, "imported_at": txn["committed_at"], **json.loads(txn["receipt_json"]), "operation": form.receipts[0],
                   "affected_paths": ["a", "b"]}
        txn |= {"operation": operation[0], "receipt_json": json.dumps(receipt)}
        conn.execute("UPDATE txns SET operation=:operation,receipt_json=:receipt_json WHERE txn_id=:txn_id", txn)
        forged_removal(conn, [txn])
        assert conn.execute(edit, (txn["txn_id"],)).rowcount
        assert not accepted(conn), operation


# --- the fixed list ---------------------------------------------------------------------------------------------


def test_a_later_column_or_another_stored_form_keeps_an_old_removal_valid(forgotten):
    conn = forgotten.connection
    for table in ("txns", "audit_effects", "item_versions", "version_identity", "item_sources", "collection_manifests",
                  "timeline_points", "version_effective", "item_rows"):
        conn.execute(f"ALTER TABLE {table} ADD COLUMN added_later TEXT DEFAULT 'later'")
    lifted(conn, "item_versions", "UPDATE item_versions SET values_json=json_pretty(values_json)")
    lifted(conn, "collection_manifests", "UPDATE collection_manifests SET schema_json=json_pretty(schema_json),"
           "natural_key_json=json_pretty(natural_key_json)")
    assert "\n" in conn.execute("SELECT values_json FROM item_versions").fetchone()[0]
    cold(conn)


def test_a_typed_conversion_after_a_removal_keeps_it_valid(store, tmp_path):
    create(store)
    add(store, WORDS, body=f"{WORDS}.\n")
    change(store, "Quiet", body="Quiet.\n")
    forget(store)
    while store.migrate_typed_encoding(CID) != "ready":
        pass
    change(store, WORDS)
    change(store, "Quiet again")
    forget(store)  # Now from a typed version, beside the plain one.
    assert WORDS not in held(store.connection)
    verified_everywhere(store, tmp_path)


def test_the_new_number_covers_the_fixed_list_and_nothing_beside_it(store):
    """Format 1 is stored in every removal: a field more or less would strand each one."""
    create(store)
    add(store, "First")
    conn = store.connection

    def number():
        return history.removed_event_number(conn, next(history.transactions(conn, CID)))

    fixed = number()
    for column, value in (("why", "other"), ("committed_at", "2026-01-01T00:00:00Z"), ("request_hash", "0" * 64),
                          ("prev_event_hash", "0" * 64), ("generation_before", 7), ("event_hash", "0" * 64)):
        conn.execute("SAVEPOINT field")
        lifted(conn, "txns", f"UPDATE txns SET {column}=? WHERE operation='append'", (value,))
        assert number() != fixed, column
        conn.execute("ROLLBACK TO field")
    lifted(conn, "txns", "UPDATE txns SET actor='other',profile_operation='other',"
           "receipt_json=json_set(receipt_json,'$.warnings',json('[\"other\"]')) WHERE operation='append'")
    assert number() == fixed
    # The encoding itself, pinned by value.
    assert removals.number("event", {"b": "é", "a": [1, None]}) == hashlib.sha256(
        'evermatter-removed-event:v1\0{"a":[1,null],"b":"é"}'.encode()).hexdigest()


# --- one transaction --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["json", typed_storage.TYPED_V2])
def test_a_stop_at_any_step_leaves_the_whole_history_or_the_whole_removal(store, tmp_path, form):
    create(store, form)
    add(store, WORDS, body=f"{WORDS}.\n", why=WORDS)
    change(store, "Quiet", body="Quiet.\n")
    before, guards = held(store.connection), triggers(store.connection)
    images = []
    forget(store, step=lambda: images.append(copied(store, tmp_path, len(images))))
    after = held(store.connection)
    assert len(images) > 10
    states = []
    for path in images:
        with closing(sqlite3.connect(path)) as conn:
            states.append(held(conn))
            assert states[-1] in (before, after) and triggers(conn) == guards
            cold(conn)
    assert states[0] == before and states[-1] == after


def test_nothing_checks_or_renders_between_the_event_and_the_cut(store, monkeypatch):
    """A page or a proof taken there would describe a state that is never stored."""
    create(store)
    add(store, "First", body=f"{WORDS}.\n", why=WORDS)
    change(store, "First", body="Quiet.\n")
    store.reconcile_views()
    page = store.root / history.main_path(store._projection_manifest(CID))
    assert WORDS in page.read_text()
    calls, verify, context = [], history.verify, history.PageContext.__init__

    def whole(conn):
        return WORDS in held(conn)

    def checked(conn, cid, **options):
        calls.append(("pending" if options.get("pending") else "check", whole(conn)))
        return verify(conn, cid, **options)

    def rendering(self, conn, *args, **options):
        calls.append(("render", whole(conn)))
        context(self, conn, *args, **options)

    monkeypatch.setattr(history, "verify", checked)
    monkeypatch.setattr(history.PageContext, "__init__", rendering)
    forget(store, step=lambda: calls.append("step"))
    recorded = calls.index(("pending", True))
    # The check before the insert sees the whole history; the commit and its publication run no other.
    assert [call for call in calls if call != "step"] == [("pending", True)]
    assert calls[recorded + 1:].count("step") > 5
    assert WORDS in page.read_text()  # The commit only queues the page.
    calls.clear()
    store.reconcile_views()
    assert calls and {seen for _, seen in calls} == {False}
    assert WORDS not in page.read_text() and LEFT in page.read_text()


# --- the schema step --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("removal", [False, True])
def test_a_program_older_than_the_checker_refuses_a_migrated_store_unchanged(store, monkeypatch, removal):
    create(store)
    add(store, WORDS)
    change(store, "Quiet")
    if removal:
        forget(store)
    path = store.handle.path
    store.handle.close()
    before = path.read_bytes()
    with monkeypatch.context() as older:
        older.setattr(schema, "SCHEMA_VERSION", schema.REMOVAL_EVENTS_SCHEMA_VERSION - 1)
        for attempt in (lambda: connection.open_reader(path),
                        lambda: connection.open_writer(path, lease_check=lambda: True)):
            with pytest.raises(connection.CollectionStoreError, match="SCHEMA_NEWER"):
                attempt()
    assert path.read_bytes() == before
    assert schema.compatibility_ids()[-1] == f"collections-store-schema-{schema.REMOVAL_EVENTS_SCHEMA_VERSION}"
    with closing(connection.open_reader(path)) as reader:
        cold(reader)


def test_the_step_changes_no_table_and_no_trigger(tmp_path, monkeypatch):
    path = tmp_path / "collections.sqlite"
    (tmp_path / "vault/Knowledge Base").mkdir(parents=True)
    with monkeypatch.context() as earlier:
        earlier.setattr(schema, "SCHEMA_VERSION", schema.REMOVAL_EVENTS_SCHEMA_VERSION - 1)
        with connection.open_writer(path, lease_check=lambda: True) as handle, library_scope():
            writer = CollectionWriter(tmp_path / "vault", handle)
            create(writer)
            add(writer, "First")
            before = handle.connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY 1,2").fetchall()
            events = handle.connection.execute("SELECT * FROM txns").fetchall()
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        assert schema.schema_version(handle.connection) == schema.REMOVAL_EVENTS_SCHEMA_VERSION
        assert handle.connection.execute("SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY 1,2").fetchall() == before
        assert handle.connection.execute("SELECT * FROM txns").fetchall() == events
        cold(handle.connection)
