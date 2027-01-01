"""The withdrawal replays what the canonical histories say both writers saved."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager, nullcontext, suppress
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_save_audit import DELTA, GAMMA, MOORINGS, MOORINGS_ID, SIGMA, body, commit, spoil
from test_save_audit_scopes import FRAME, governed, passed  # noqa: F401
from test_save_audit_scopes import page as titled
from test_vault_store_migration import ALPHA, vault  # noqa: F401
from test_vault_store_read_write import rows, stored, writer  # noqa: F401

from evermatter import (
    due_state_queue,
    mode,
    read_engine_client,
    runtime_resources,
    save_door,
    save_rebuild,
    save_rebuild_vectors,
    save_route,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    chain,
    connection,
    date_index,
    preview,
    reference_index,
    runtime,
)
from evermatter.governance import egress, membership
from evermatter.governance.principal import library_scope
from evermatter.structured_collections import CollectionError
from evermatter.vault_store import derivation, read, verify, write

COMMAND = "add_observation"
# Each statement removes or corrupts a projection of a page in the withdrawn interval.
PAGE_FAULTS = {
    "pages": "UPDATE pages SET title = 'Wrong title' WHERE path = ?",
    "wikilink_keys": "DELETE FROM wikilink_keys WHERE path = ?",
    "graph_nodes": "UPDATE graph_nodes SET text = 'Wrong graph text' WHERE path = ?",
    "graph_edges": "DELETE FROM graph_edges WHERE source_path = ?",
    "inbound_links": "DELETE FROM inbound_links WHERE source_path = ?",
    "title_fts": "DELETE FROM title_fts WHERE rowid IN (SELECT rowid FROM pages WHERE path = ?)",
    "tri": "DELETE FROM tri WHERE rowid IN (SELECT rowid FROM pages WHERE path = ?)",
}

# What the commit of a page stores beside its bytes, which no projection derives: how to read it, and a fault in it.
BESIDE_THE_PAGE = {
    "header": ("SELECT frontmatter_json FROM store_pages WHERE path = ?",
               "UPDATE store_pages SET frontmatter_json = '{}' WHERE path = ?"),
    "custody": ("SELECT * FROM store_canonicity WHERE path = ?",
                "UPDATE store_canonicity SET origin = 'migration', format = 'pdf', size = 1 WHERE path = ?"),
    "custody row": ("SELECT * FROM store_canonicity WHERE path = ?", "DELETE FROM store_canonicity WHERE path = ?"),
    "path key": ("SELECT * FROM store_path_keys WHERE path = ?",
                 "UPDATE store_path_keys SET path_key = 'a wrong key', name_key = 'a wrong name' WHERE path = ?"),
}

#: What an import of a whole store leaves in the histories. The interval then names less than what was saved.
STORE_REPLACED = ("INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
                  "SELECT revision, NULL, 'migrate', 'migration', NULL, 'invented', '2030-01-01T00:00:00Z' FROM store_mode")


def _open(writer, epoch="first", command=COMMAND) -> bool:  # noqa: F811
    with writer.handle.transaction(collection_free=True) as tx:
        return save_rebuild.open_window(tx, command, epoch)


def _window(writer):  # noqa: F811
    return save_rebuild.interval(writer.connection)


def _withdraw(writer, state=None):  # noqa: F811
    return save_rebuild.stage(writer, lambda _root, _command: state)


def _replay(writer):  # noqa: F811
    while _withdraw(writer):
        derivation.drain(writer.root, writer)


def _backup(writer, target):  # noqa: F811
    with closing(sqlite3.connect(target)) as exact:
        writer.connection.backup(exact)


@contextmanager
def _lent(writer):  # noqa: F811
    """``writer`` as the service lends it: behind the guard that ends with the loan."""
    scope = runtime._Scope()
    try:
        yield scope.wrap(writer)
    finally:
        scope.close()


def _vector_turns_on_fixture_writer(writer, monkeypatch):  # noqa: F811
    """Keep vector progress on the fixture writer instead of a second thread."""
    def persist(_root, window, through, error=None):
        with writer.handle.transaction(collection_free=True) as tx:
            window.vector_through, window.error = through, error
            save_rebuild._keep(tx, window)

    monkeypatch.setattr(save_rebuild, "watching", lambda _root: True)
    monkeypatch.setattr(save_rebuild, "record_vectors", persist)


class _Service:
    """The rebuild's worker, turned by hand, on the fixture's writer. ``on`` holds the commands that are switched on."""

    def __init__(self, writer, monkeypatch, on) -> None:  # noqa: F811
        self.writer, self.on, self.worker = writer, on, save_rebuild.Worker()
        self.refusals: list[Exception] = []
        self.server = SimpleNamespace(root=writer.root, _idle_released=lambda: False, runtime=SimpleNamespace(
            path=connection.store_path(writer.root), reader_pool=lambda: None))
        self.reminders_asked = 0
        self.reminders = SimpleNamespace(lock=nullcontext(), lost=False, rebuilding=False, saved_payload=None,
                                         published=None, _mark_lost=self._rebuild_reminders)
        monkeypatch.setattr(save_rebuild, "activation", lambda _root, command: self.on.get(command))
        monkeypatch.setattr(preview, "preview_store", self._lend)
        monkeypatch.setattr(due_state_queue, "_held", lambda _root: self.reminders)
        self.worker.watch()

    def _rebuild_reminders(self, *, inline):
        self.reminders_asked += 1

    @contextmanager
    def _lend(self, _root, _runtime):
        if self.refusals:
            raise self.refusals.pop()
        with _lent(self.writer) as writer:  # noqa: F811
            yield writer

    def turn(self, turns=1) -> None:
        for _ in range(turns):
            self.worker.next_at = 0.0
            self.worker.turn(self.server, 0.0)
            derivation.drain(self.writer.root, self.writer)

    def report(self) -> dict:
        return save_rebuild.status(self.writer.root)["store"]


def test_a_withdrawal_rebuilds_the_store_once_and_what_stays_on_opens_again(stored, writer, monkeypatch):  # noqa: F811
    """Catches a rebuild for each command of an interval that they share, and a command that a withdrawal of another
    one leaves with an interval that has ended."""
    service = _Service(writer, monkeypatch, {COMMAND: "first", "create_note": "second"})
    assert _open(writer)
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    assert _open(writer, "second", "create_note")
    commit(writer, "create_note", DELTA, body("Delta log", "Notes from [[Gamma log]]."))
    derivation.drain(stored, writer)
    service.turn()
    handed, enqueue = [], derivation.enqueue
    monkeypatch.setattr(derivation, "enqueue", lambda tx, paths, *rest, **more: (
        handed.extend(paths), enqueue(tx, paths, *rest, **more)))

    service.on.clear()
    service.turn(12)
    assert sorted(handed) == sorted([GAMMA, DELTA])
    head, _ = save_rebuild._heads(writer.connection)
    service.on["create_note"] = "second"
    assert _open(writer, "second", "create_note"), "a command that is on did not open again after the rebuild"
    assert service.report()["audit_start"] == head
    assert not _open(writer, "other", "create_note"), "a switch that went off and on again kept its interval"


@pytest.mark.parametrize(("engine", "memory", "served", "state"), [
    ("on", "64", True, "open"),  # the release of this test has no engine, as while one is down
    ("off", "64", True, "rebuilding"),
    ("on", "", True, "rebuilding"),
    ("off", "64", False, "open"),  # a command line that holds the store has the settings of its shell
])
def test_a_setting_that_turns_the_engine_off_ends_the_opening(
    stored, writer, monkeypatch, engine, memory, served, state,  # noqa: F811
):
    """Catches rows of a core that nobody runs any more and that no rebuild writes again."""
    real = save_rebuild.activation
    service = _Service(writer, monkeypatch, {})
    monkeypatch.setattr(save_rebuild, "activation", real)
    monkeypatch.setattr(save_route, "is_on", lambda _command: True)
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(runtime_resources.READ_ENGINE_MEMORY_ENV, "64")
    assert _open(writer, save_rebuild.activation(stored, COMMAND))
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    service.turn()
    assert service.report()["state"] == "open"

    monkeypatch.setenv(read_engine_client.SWITCH_ENV, engine)
    monkeypatch.setenv(runtime_resources.READ_ENGINE_MEMORY_ENV, memory)
    if not served:
        service.reminders = None
    service.turn()
    assert service.report()["state"] == state


def test_the_first_save_on_the_store_thread_opens_and_is_made_by_the_core(stored, monkeypatch):  # noqa: F811
    """Catches an opening that waits for the thread that it runs on. Then no save of a store vault reaches the core."""
    from test_queued_core_save import _beside, _Core
    from test_vault_store_served import call, store_thread

    real, core, threads = save_rebuild.admit, _beside(_Core("never"), monkeypatch), []
    monkeypatch.setattr(save_rebuild, "admit", lambda *asked: (threads.append(threading.current_thread()), real(*asked))[1])
    monkeypatch.setattr(save_door, "follow_saved", lambda _root, reply: reply.terminal)
    monkeypatch.setattr(save_route, "_python_refuses", lambda *_: None)
    monkeypatch.setenv(read_engine_client.SWITCH_ENV, "on")
    monkeypatch.setenv(runtime_resources.READ_ENGINE_MEMORY_ENV, "64")
    monkeypatch.setenv(f"{save_route.SETTING_PREFIX}{COMMAND.upper()}", "on")
    with store_thread(stored), suppress(ValueError):  # Python refuses a save to this kind of page
        call(stored, "observe_memory", path=ALPHA, operation="add", category="finding",
             content="The invented tide gauge is read at noon.", idempotency_key="the-tide-gauge")
        assert threads == [runtime._SERVERS[stored.resolve()].thread]
        assert save_rebuild.status(stored)["store"]["state"] == "open"
    assert len(core.saved) == 1, "the save went to Python"


def _withdrawn(writer, monkeypatch, paths=(GAMMA,)) -> _Service:  # noqa: F811
    """The service of a store in which the core saved ``paths`` and whose owner then took the command back."""
    service = _Service(writer, monkeypatch, {COMMAND: "first"})
    assert _open(writer)
    for path in paths:
        commit(writer, COMMAND, path, body("Invented log", "Notes from [[Alpha]]."))
    derivation.drain(writer.root, writer)
    service.on.clear()
    return service


def test_a_rebuild_ends_without_an_encoder_beside_a_sidecar_of_before(stored, writer, monkeypatch):  # noqa: F811
    from test_vault_store_embeddings import catch_up, index_of, install_encoder

    from evermatter import readiness

    service = _withdrawn(writer, monkeypatch)
    install_encoder(monkeypatch)
    try:
        catch_up(stored)
        assert index_of(stored).store_stamps([GAMMA])
    finally:
        readiness.reset()
    service.turn(8)
    assert service.report()["owes"] == ["vectors"], "an encoder is there, so its worker writes the vectors"
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")  # the service starts again without its encoder
    service.turn(4)
    assert service.report()["state"] == "completed"
    assert service.report()["vectors_skipped"] == "embeddings_disabled"


def test_reminders_are_rebuilt_while_the_vectors_wait(stored, writer, monkeypatch):  # noqa: F811
    from test_vault_store_embeddings import install_encoder

    from evermatter import embeddings, readiness
    from evermatter.vault_store import vectors

    service = _withdrawn(writer, monkeypatch)
    install_encoder(monkeypatch)
    _vector_turns_on_fixture_writer(writer, monkeypatch)
    monkeypatch.setattr(embeddings, "_load_model", lambda: "embedding_model_load_failed")
    try:
        service.turn(8)
        assert service.reminders_asked == 1
        assert vectors.drain(stored).blocked == "embedding_model_load_failed"
        report = service.report()
        assert (report["state"], report["owes"]) == ("rebuilding", ["vectors"])
        assert report["stopped"] == "embedding_model_load_failed", "the status does not say why the rebuild waits"
    finally:
        readiness.reset()


def test_a_turn_that_fails_is_logged_once_and_named_in_the_status(stored, writer, monkeypatch, caplog):  # noqa: F811
    service = _withdrawn(writer, monkeypatch)
    service.turn()
    for _ in range(2):
        service.refusals.append(OpError("INVENTED_REFUSAL", "The invented turn did not run."))
        service.turn()
        assert service.report()["stopped"] == "INVENTED_REFUSAL"
    assert [record.message for record in caplog.records if "INVENTED_REFUSAL" in record.message] == [
        "the rebuild after a withdrawal will retry (INVENTED_REFUSAL)"]
    service.turn(8)
    assert (service.report()["state"], service.report()["stopped"]) == ("completed", None)


def test_each_reader_is_told_only_while_the_rebuild_runs(stored, writer, monkeypatch):  # noqa: F811
    """A person who reads in between must not take a gap for the whole answer."""
    def told() -> list[bool]:
        search = read.request_registry_notice(stored)
        records, plans, saved, refused = (
            egress.postfilter(command, reply, stored, request_kwargs={"action": action}) for command, action, reply in (
                ("record_memory", "query", {"rows": []}), ("plan_memory", "query", {"rows": []}),
                ("record_memory", "append", {"outcome": "committed"}), ("record_memory", "query", {"error": {"code": "INVENTED"}})))
        assert "notice" not in saved and "notice" not in refused
        return [search is not None and save_rebuild.NOTICE in search["notice"],
                *(reply.get("notice") == save_rebuild.NOTICE for reply in (records, plans))]

    with library_scope():
        service = _withdrawn(writer, monkeypatch)
        assert told() == [False] * 3
        service.turn()
        assert (service.report()["state"], told()) == ("rebuilding", [True] * 3)
        service.turn(8)
        assert (service.report()["state"], told()) == ("completed", [False] * 3)


def test_a_page_that_no_turn_can_derive_does_not_keep_the_rebuild_open(stored, writer, monkeypatch):  # noqa: F811
    service = _withdrawn(writer, monkeypatch, (GAMMA, DELTA))
    failed = "UPDATE store_derivation_queue SET attempts = ?, failed_code = 'INVENTED', retry_at = '9999-01-01T00:00:00Z' WHERE path = ?"
    enqueue = derivation.enqueue

    def fails(tx, paths, *rest, **more):
        enqueue(tx, paths, *rest, **more)
        tx.execute(failed, (derivation.ATTEMPTS, GAMMA))

    monkeypatch.setattr(derivation, "enqueue", fails)
    service.turn(8)
    assert service.report()["state"] == "completed"
    assert derivation.lag(writer.connection)[1] == 1, "the page that failed is not named to a reader"


def test_a_collection_that_no_longer_parses_is_named_and_left_out(stored, writer, monkeypatch):  # noqa: F811
    from test_collection_store_writer import CID, KEY, manifest_text

    dated = manifest_text().replace("storage:", "dated: {starts: seen}\nstorage:").replace(
        "    count: {type: integer}\n", "    count: {type: integer}\n    seen: {type: date}\n")
    (first, first_id), (_, second_id) = pairs = [
        (MOORINGS, MOORINGS_ID), (MOORINGS.replace("Moorings", "Buoys"), MOORINGS_ID.replace("3", "5"))]
    for path, cid in pairs:
        writer.create_collection(path, dated.replace(CID, cid), why="Set up the invented collection.", scaffold=False)
        while writer.migrate_typed_encoding(cid) == "building":
            pass
    assert _open(writer)
    for cid in (first_id, second_id):
        writer.append_record(cid, item={"title": "Pilot boat", "seen": "2030-01-02"}, item_key=KEY,
                             why="Record the invented sighting.")
        writer.backfill_derived(cid)
    dates = "SELECT collection_id, count(*) FROM item_dates GROUP BY collection_id"
    spoil(writer, ("DELETE FROM item_dates", ()))
    read = type(writer)._collection_manifest

    def unparsable(self, row, **kwargs):
        if row["collection_id"] == first_id:
            raise CollectionError("INVALID_MANIFEST", "the invented manifest does not parse")
        return read(self, row, **kwargs)

    monkeypatch.setattr(type(writer), "_collection_manifest", unparsable)
    service = _Service(writer, monkeypatch, {})
    service.turn(12)
    assert service.report()["state"] == "completed"
    assert service.report()["skipped"] == {first: "INVALID_MANIFEST"}
    assert writer.connection.execute(dates).fetchall() == [(second_id, 1)]


@pytest.mark.parametrize(("reason", "event"), [
    ("store_replaced", STORE_REPLACED),
    ("record_unreadable", "UPDATE store_meta SET value = '{\"of\": \"another release\"}' WHERE key = 'save_rebuild:store'"),
])
def test_what_the_histories_do_not_name_is_found_in_the_whole_store(stored, writer, monkeypatch, reason, event):  # noqa: F811
    """Catches a rebuild that gives up for good, and one that repairs only what the interval names."""
    query, fault = BESIDE_THE_PAGE["header"]
    title = "SELECT title FROM pages WHERE path = ?"

    def alpha():
        return [writer.connection.execute(sql, (ALPHA,)).fetchall() for sql in (query, title)]

    expected = alpha()
    service = _withdrawn(writer, monkeypatch)
    spoil(writer, (event, ()), (fault, (ALPHA,)), (PAGE_FAULTS["pages"], (ALPHA,)))
    assert alpha() != expected
    monkeypatch.setattr(save_rebuild, "PAGE_BATCH", 2)
    service.turn(30)
    assert (service.report()["state"], service.report()["whole"]) == ("completed", reason)
    assert alpha() == expected
    assert _open(writer, "second"), "the command cannot open again"


def test_opening_is_kept_once_and_only_the_withdrawn_interval_is_replayed(stored, writer, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(save_rebuild, "PAGE_BATCH", 1)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert _open(writer)
    opened = _window(writer)
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    commit(writer, "python", ALPHA, body("Alpha", "The other writer updated [[Gamma log]].").replace(
        b"type: note", b"type: note\nrelated: ['[[Gamma log]]']"))
    assert _open(writer)
    assert _window(writer) == opened
    derivation.drain(stored, writer)

    expected = tmp_path / "python.sqlite"
    _backup(writer, expected)
    def compare():
        return verify.compare_tables(writer.connection, expected, only=PAGE_FAULTS)

    assert set(compare().tables) == PAGE_FAULTS.keys()
    assert compare().differences == ()
    for table, fault in PAGE_FAULTS.items():
        spoil(writer, (fault, (ALPHA,)))
        assert table in {diff.table for diff in compare().differences}

    # The first turn persists the upper endpoint. The second hands on the first batch.
    assert _withdraw(writer)
    withdrawn = _window(writer)
    assert withdrawn.audit_end > opened.audit_start
    assert not _open(writer, "next")
    assert _withdraw(writer)
    queued = _window(writer)
    assert queued.audit_through > opened.audit_start
    # A worker that only has the store takes up that cursor. No audit entry or authored byte changes.
    before = save_rebuild._heads(writer.connection)
    _replay(writer)
    assert save_rebuild._heads(writer.connection) == before
    assert _window(writer).audit_through == withdrawn.audit_end
    assert compare().differences == ()
    print(f"PAGE-COMPARISON tables={len(PAGE_FAULTS)} faults_seen={len(PAGE_FAULTS)}")


@pytest.mark.parametrize("waits", [False, True], ids=["alone", "beside a queued save"])
@pytest.mark.parametrize(("path", "says"), [
    (GAMMA, "Waits for [[Gamma log]]."),
    ("Knowledge Base/Entities/Libraries/Amber Registry.md", "The Amber Registry replied."),
], ids=["links to it", "names it in its prose"])
def test_a_page_that_points_to_one_the_core_made_gets_its_rows_again(stored, writer, path, says, waits):  # noqa: F811
    def made(more=""):
        if path == GAMMA:
            return body("Gamma log", f"Made by the core.{more}")
        header = "---\ntitle: Amber Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n"
        return f"{header}\nMade by the core.{more}\n".encode()

    commit(writer, "python", ALPHA, body("Alpha", says).replace(b"type: note", b"type: insight"))
    derivation.drain(stored, writer)
    assert _open(writer)
    commit(writer, COMMAND, path, made())
    derivation.drain(stored, writer)

    def edges():
        return writer.connection.execute("SELECT * FROM graph_edges WHERE source_path = ? ORDER BY 1, 2, 3", (ALPHA,)).fetchall()

    expected = edges()
    assert expected
    spoil(writer, ("DELETE FROM graph_edges WHERE source_path = ?", (ALPHA,)))
    assert _withdraw(writer)
    if waits:
        commit(writer, "python", path, made(" Edited since."))
    _replay(writer)
    assert edges() == expected


OPEN_TO_ALL = "scope_set_id = (SELECT scope_set_id FROM scope_set WHERE scope_ids = '[]')"


@pytest.mark.parametrize(("path", "more", "statement"), [
    pytest.param(GAMMA, "sensitivity: [health]\n", f"UPDATE page_scope_set SET {OPEN_TO_ALL} WHERE path = ?", id="open to all"),
    pytest.param(GAMMA, "sensitivity: [health]\n", "DELETE FROM page_scope_set WHERE path = ?", id="a lost entry"),
    pytest.param(FRAME, "parent_media: Knowledge Base/Evidence/Video/harbour.mp4\n",
                 f"UPDATE page_scope_set SET state = 'resolved', inherit_path = NULL, {OPEN_TO_ALL} WHERE path = ?",
                 id="an entry where Python makes none"),
    pytest.param(GAMMA, None, f"UPDATE page_scope_set SET state = 'resolved', {OPEN_TO_ALL} WHERE path = ?",
                 id="an entry where Python fails"),
])
def test_a_wrong_entry_of_who_may_read_a_page_is_right_after_the_rebuild_alone(
    governed, writer, monkeypatch, path, more, statement,  # noqa: F811
):
    """Catches a page that stays open to a reader whom the policy keeps out, after the notice said that Evermatter makes its
    entry anew and that nothing is left to do."""
    if more is None:
        monkeypatch.setattr(membership, "evaluate_subject", lambda *_args: 1 // 0)
    entry = ("SELECT p.epoch, p.sha256, p.state, p.inherit_path, p.inherit_sha256, s.scope_ids FROM page_scope_set AS p "
             "LEFT JOIN scope_set AS s USING (scope_set_id) WHERE p.path = ?")
    assert _open(writer)
    commit(writer, COMMAND, path, titled("Gamma log", "The tide table.", more or ""))
    derivation.drain(governed, writer)
    passed(governed, writer)
    right = rows(governed, entry, path)
    spoil(writer, (statement, (path,)))
    passed(governed, writer)
    assert right and rows(governed, entry, path) != right, "the pass of the scopes takes an entry of this policy for a right one"
    _replay(writer)
    assert rows(governed, entry, path) == right


@pytest.mark.parametrize("part", BESIDE_THE_PAGE)
def test_what_a_page_stores_beside_its_bytes_is_written_again(stored, writer, part):  # noqa: F811
    query, fault = BESIDE_THE_PAGE[part]
    assert _open(writer)
    commit(writer, COMMAND, GAMMA, body("Gamma log", "Notes from [[Alpha]]."))
    derivation.drain(stored, writer)
    expected = writer.connection.execute(query, (GAMMA,)).fetchall()
    assert expected
    spoil(writer, (fault, (GAMMA,)))
    assert writer.connection.execute(query, (GAMMA,)).fetchall() != expected
    _replay(writer)
    assert writer.connection.execute(query, (GAMMA,)).fetchall() == expected


@pytest.mark.parametrize("whole", [False, True], ids=["interval", "whole store"])
def test_a_path_that_a_page_or_a_file_has_left_keeps_no_key_and_no_custody(stored, writer, whole):  # noqa: F811
    """Catches a name that stays taken after a move, a delete or a restore of the core, and a lost key of a file that stands."""
    old, new, side = GAMMA, "Knowledge Base/Notes/Insights/Gamma moved.md", "Knowledge Base/_trash/gone.md.meta.json"
    kept = "Knowledge Base/_trash/kept.md.meta.json"
    commit(writer, "python", old, body("Gamma log", "Notes from [[Alpha]]."))
    derivation.drain(stored, writer)
    assert _open(writer)

    def change(**what):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, COMMAND, **what))

    change(moves=(write.PageMove(old, new),), binaries=tuple(write.BinaryRecord(path, "a" * 64, 7) for path in (side, kept)))
    change(binary_deletes=(write.BinaryDelete(side),))
    derivation.drain(stored, writer)
    paths = (old, new, side, kept)

    def beside():
        return [writer.connection.execute(f"SELECT * FROM {table} WHERE path IN (?, ?, ?, ?) ORDER BY path", paths).fetchall()
                for table in ("store_path_keys", "store_canonicity")]

    expected = beside()
    assert [[row[0] for row in rows] for rows in expected] == [sorted((new, kept))] * 2
    leftover = (("INSERT INTO store_path_keys(path, path_key, name_key) VALUES (?, 'left', 'left')", (path,)) for path in (old, side))
    spoil(writer, *leftover,
          ("INSERT INTO store_canonicity(path, origin, sha256, size, format, derivation, revision) "
           "SELECT ?, origin, sha256, size, format, derivation, revision FROM store_canonicity WHERE path = ?", (old, new)),
          ("DELETE FROM store_path_keys WHERE path = ?", (kept,)), ("DELETE FROM store_canonicity WHERE path = ?", (kept,)))
    assert beside() != expected
    if whole:
        spoil(writer, (STORE_REPLACED, ()))
    _replay(writer)
    assert bool(_window(writer).whole) == whole
    assert beside() == expected


def test_a_row_the_other_writer_saved_gets_its_date_and_references_again(stored, writer):  # noqa: F811
    from test_collection_store_writer import CID, KEY, manifest_text

    dated = manifest_text().replace(CID, MOORINGS_ID).replace(
        "storage:", "dated: {starts: seen}\nstorage:"
    ).replace("    count: {type: integer}\n",
              "    count: {type: integer}\n    seen: {type: date}\n    related: {type: link}\n")
    writer.create_collection(MOORINGS, dated, why="Set up the invented collection.", scaffold=False)
    while writer.migrate_typed_encoding(MOORINGS_ID) == "building":
        pass
    assert _open(writer)
    writer.append_record(MOORINGS_ID, item={"title": "Pilot boat", "seen": "2030-01-02", "related": "[[Alpha]]"},
                         item_key=KEY, why="Record the invented sighting.")
    writer.backfill_derived(MOORINGS_ID)
    queries = (
        "SELECT * FROM item_dates WHERE collection_id = ? ORDER BY row_id",
        "SELECT * FROM item_references WHERE collection_id = ? ORDER BY row_id, field_path, match",
    )

    def contents(query):
        return writer.connection.execute(query, (MOORINGS_ID,)).fetchall()

    expected = [contents(query) for query in queries]
    assert all(expected)
    with writer.handle.transaction() as tx:
        # The collection that the vault was migrated with has a row of the same key.
        (row_id,) = tx.execute("SELECT row_id FROM item_rows WHERE collection_id = ? AND item_key = ?",
                               (MOORINGS_ID, KEY)).fetchone()
        date_index.forget(tx, row_id)
        reference_index.forget(tx, row_id)
    assert [contents(query) for query in queries] == [[], []]
    before = chain.verify_store_chain(writer.connection)
    with _lent(writer) as lent:
        _replay(lent)
    assert save_rebuild.interval(writer.connection).skipped == {}
    assert [contents(query) for query in queries] == expected
    assert chain.verify_store_chain(writer.connection) == before
    print(f"ROW-COMPARISON tables={len(queries)} faults_seen={len(queries)}")


def test_withdrawal_rebuilds_totals_without_subtracting_a_retraction_twice(stored, writer):  # noqa: F811
    from test_collection_rollups import DAILY, manifest
    from test_collection_store_writer import KEY, OTHER

    writer.create_collection(MOORINGS, manifest(rollups={"daily": DAILY}, cid=MOORINGS_ID),
                             why="Set up totals for invented readings.", scaffold=False)
    assert _open(writer)
    for key, name, value in ((KEY, "red", 10), (OTHER, "green", 20)):
        # Without its own offset, a reading in UTC has no local day and stands in no total.
        writer.append_record(MOORINGS_ID, item={"id": name, "start": "2030-01-02T10:00:00Z", "utc_offset": "+00:00",
                                                "calories": value}, item_key=key, why="Save an invented reading.")
    container, version = writer.current_guards(MOORINGS_ID, KEY)
    writer.retract_record(MOORINGS_ID, item_key=KEY, expected_container_hash=container,
                          expected_item_version=version, why="Retract one invented reading.")
    queries = (
        "SELECT * FROM rollup_buckets ORDER BY rollup_id, bucket, groups",
        "SELECT * FROM rollup_members ORDER BY rollup_id, bucket, groups, row_id",
    )
    expected = [writer.connection.execute(query).fetchall() for query in queries]
    assert all(expected)
    spoil(writer, ("DELETE FROM rollup_buckets", ()), ("DELETE FROM rollup_members", ()))
    assert [writer.connection.execute(query).fetchall() for query in queries] != expected
    _replay(writer)
    assert _window(writer).rollups_done
    assert [writer.connection.execute(query).fetchall() for query in queries] == expected


def test_vectors_are_reencoded_even_with_a_current_stamp(stored, writer, monkeypatch):  # noqa: F811
    from test_vault_store_embeddings import HARBOUR, catch_up, index_of, install_encoder

    from evermatter import readiness

    encoder = install_encoder(monkeypatch)
    try:
        assert _open(writer)
        commit(writer, COMMAND, ALPHA, HARBOUR)
        derivation.drain(stored, writer)
        catch_up(stored)
        index = index_of(stored)
        stamp = index.store_stamps([ALPHA])[ALPHA]
        sql = "SELECT chunk_idx, chunk_text, vector FROM chunks WHERE file_path = ? ORDER BY chunk_idx"
        with closing(sqlite3.connect(index.path)) as db, db:
            expected = db.execute(sql, (ALPHA,)).fetchall()
            assert expected
            db.execute("UPDATE chunks SET vector = zeroblob(length(vector)) WHERE file_path = ?", (ALPHA,))
            assert db.execute(sql, (ALPHA,)).fetchall() != expected
        index.record_store_stamps({ALPHA: stamp})
        _replay(writer)
        assert _window(writer).vector_through == _window(writer).audit_start

        _vector_turns_on_fixture_writer(writer, monkeypatch)
        encoder.texts.clear()
        report = save_rebuild_vectors.turn(stored, index, None, 4, 4)
        assert report.embedded == 1 and report.owed == 0
        assert encoder.texts
        assert _window(writer).vector_through == _window(writer).audit_end
        with closing(sqlite3.connect(index.path)) as db:
            assert db.execute(sql, (ALPHA,)).fetchall() == expected
        print("VECTOR-COMPARISON tables=1 faults_seen=1")
    finally:
        readiness.reset()


def test_a_page_without_vectors_holds_back_neither_a_later_save_nor_the_rebuild(stored, writer, monkeypatch):  # noqa: F811
    """Catches a rebuild that stays at one page for good, and one that lets no later save into search by meaning."""
    from test_vault_store_embeddings import HARBOUR, catch_up, index_of, install_encoder

    from evermatter import embeddings, readiness, runtime_resources
    from evermatter.vault_store import vectors

    install_encoder(monkeypatch)
    rows_from_source = embeddings.parent_rows_from_source

    def over_budget(root, index, rel, *args, **kwargs):
        if rel == GAMMA:
            raise runtime_resources.PreparationBudgetExceeded("semantic preparation budget exceeded")
        return rows_from_source(root, index, rel, *args, **kwargs)

    monkeypatch.setattr(embeddings, "parent_rows_from_source", over_budget)
    try:
        assert _open(writer)
        for rel in (GAMMA, DELTA, SIGMA):
            commit(writer, COMMAND, rel, body("Invented log", "An invented observation about a tide."))
        derivation.drain(stored, writer)
        catch_up(stored)
        _replay(writer)
        commit(writer, "python", ALPHA, HARBOUR)
        derivation.drain(stored, writer)
        _vector_turns_on_fixture_writer(writer, monkeypatch)

        index = index_of(stored)
        (sha256,) = writer.connection.execute("SELECT sha256 FROM store_pages WHERE path = ?", (ALPHA,)).fetchone()
        assert index.store_stamps([ALPHA])[ALPHA].sha256 != sha256
        for _ in range(2):  # one page a turn
            vectors.drain(stored, pages=2)
        assert index.store_stamps([ALPHA])[ALPHA].sha256 == sha256
        assert _window(writer).vector_through < _window(writer).audit_end
        catch_up(stored)
        assert _window(writer).vector_through == _window(writer).audit_end
        assert index.store_stamps([GAMMA])[GAMMA].owed, "the page that has no vectors is no longer owed any"
    finally:
        readiness.reset()


def test_a_save_during_a_rebuild_turn_does_not_make_the_turn_start_over(stored, writer, monkeypatch):  # noqa: F811
    """Catches a turn that a save ends early: it records no place, so steady saves would hold the rebuild for good."""
    from test_vault_store_embeddings import HARBOUR, catch_up, index_of, install_encoder

    from evermatter import embeddings, readiness
    from evermatter.vault_store import vectors

    install_encoder(monkeypatch)
    rows_from_source = embeddings.parent_rows_from_source
    prepared = []

    def save_meanwhile(root, index, rel, *args, **kwargs):
        prepared.append(rel)
        if len(prepared) == 1:
            commit(writer, "python", ALPHA, HARBOUR)
        return rows_from_source(root, index, rel, *args, **kwargs)

    try:
        assert _open(writer)
        for rel in (GAMMA, DELTA, SIGMA):
            commit(writer, COMMAND, rel, body("Invented log", "An invented observation about a tide."))
        derivation.drain(stored, writer)
        catch_up(stored)
        _replay(writer)
        _vector_turns_on_fixture_writer(writer, monkeypatch)
        monkeypatch.setattr(embeddings, "parent_rows_from_source", save_meanwhile)
        monkeypatch.setattr(vectors, "SAVE_WAITS_SECONDS", 0.0)

        report = vectors.drain(stored, pages=8)
        assert sorted(prepared) == sorted((GAMMA, DELTA, SIGMA))
        assert report.more and _window(writer).vector_through == _window(writer).audit_end
        vectors.drain(stored, pages=8)
        assert prepared[3] == ALPHA, "the turn after a rebuild does not go to the save"
        assert ALPHA in index_of(stored).store_stamps([ALPHA])
    finally:
        readiness.reset()


def test_a_switch_cycle_between_turns_still_ends_the_opening(tmp_path, monkeypatch):
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("EVERMATTER_SAVE_AUDIT", "on")
    monkeypatch.setattr(save_route.connection, "wal_reset_fixed", lambda *_: True)
    save_route.switch([COMMAND], "on")
    first = mode.read_config().get("save_core_epochs", {}).get(COMMAND)
    assert first, "the owner switch left no opening identity"
    save_route.switch([COMMAND], "on")
    assert mode.read_config()["save_core_epochs"][COMMAND] == first
    save_route.switch([COMMAND], "off")
    save_route.switch([COMMAND], "on")
    assert mode.read_config()["save_core_epochs"][COMMAND] != first


@pytest.mark.parametrize("saves", [10, 1_000, 10_000])
@pytest.mark.skipif(not os.environ.get("EVERMATTER_MEASURE_SAVE_REBUILD"),
                    reason="Run the invented-vault measurement explicitly on a runner.")
def test_measure_page_rebuild(stored, writer, saves, monkeypatch):  # noqa: F811
    """Time withdrawal of one generated page per save, with optional vector and due passes."""
    from evermatter import due_state, readiness

    full = bool(os.environ.get("EVERMATTER_MEASURE_FULL_SAVE_REBUILD"))
    if full:
        from test_vault_store_embeddings import index_of, install_encoder

        install_encoder(monkeypatch)
        _vector_turns_on_fixture_writer(writer, monkeypatch)
    else:
        monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert _open(writer)
    for count in range(saves):
        title = f"Generated tide note {count:05}"
        rel = GAMMA.rsplit("/", 1)[0] + f"/{title}.md"
        commit(writer, "invented_save", rel, body(title, "An invented observation about a tide."))
        if (count + 1) % 128 == 0:
            derivation.drain(stored, writer)
    derivation.drain(stored, writer)
    began = time.perf_counter()
    _replay(writer)
    page_seconds = time.perf_counter() - began
    coverage = "page-queue"
    if full:
        try:
            index = index_of(stored)
            for _ in range(saves + 1):
                turn = save_rebuild_vectors.turn(stored, index, None, 32, 16)
                if turn is None:
                    break
                assert turn.blocked is None and not turn.owed, turn
            assert _window(writer).vector_through == _window(writer).audit_end
            due_state.reconcile(stored)
            assert due_state.load(stored) is not None
            coverage = "page-vector-due-with-fixture-encoder"
        finally:
            readiness.reset()
    seconds = time.perf_counter() - began
    replayed = _window(writer).audit_end - _window(writer).audit_start
    assert replayed == saves
    assert writer.connection.execute("SELECT COUNT(*) FROM store_derivation_queue").fetchone() == (0,)
    print(f"REBUILD pages={replayed} saves={saves} seconds={seconds:.3f} "
          f"page_seconds={page_seconds:.3f} workload={coverage}")
