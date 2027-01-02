"""What a service does about commits that it did not make: follow the save core's, distrust every other one.

The process-level proof is `test_store_second_writer`. These tests hold the parts that it cannot single out.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import os
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_derivation_queue import commit_pending_pages
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import put, rows, stored, writer  # noqa: F401
from test_vault_store_served import worker_writes
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    artifact_role_state,
    capture_sweep,
    due_state,
    due_state_queue,
    find_corpus,
    memory_refs,
    ownership_rotation,
    request_budget,
    review_state,
    save_door,
    save_protocol,
    save_settle,
    semantic_contract,
    write_advice,
    writer_lease,
)
from evermatter.collection_store import connection, core_witness, runtime
from evermatter.governance import artifact_census
from evermatter.vault_store import derivation, foreign_commits, read, rederive, write
from evermatter.vocabulary import registry

PAGE = "Knowledge Base/Notes/Insights/{}.md"
REFERENCE = memory_refs.memory_ref("00000000-0000-4000-8000-0000000000e1")
REVISION = "SELECT revision FROM store_mode WHERE id = 1"


def page(name: str, text: str = "Invented text.") -> bytes:
    return f"---\ntype: insight\ntitle: {name}\n---\n\n# {name}\n\n{text}\n".encode()


def identified(name: str) -> bytes:
    """The page with an identity, as every page that the core saves has one."""
    return page(name).replace(b"---\n", f"---\n{memory_refs.ID_FIELD}: {uuid.uuid4()}\n".encode(), 1)


@pytest.fixture
def followed(served, monkeypatch):  # noqa: F811
    """A followed vault whose census is published, and the list of times its caches were dropped."""
    dropped = []
    drop = foreign_commits._drop
    foreign_commits.begin(served)
    monkeypatch.setattr(foreign_commits, "_drop", lambda root: dropped.append(root) or drop(root))
    assert artifact_census.rebuild_published(served, eager=True)
    yield served, dropped
    foreign_commits.stop(served)


@contextmanager
def another_process(monkeypatch, *, marked: bool):
    """Commits of the block are a second process's: nothing here hears of them, and the core's mark may be missing."""
    begin = connection.WriterConnection.transaction

    @contextmanager
    def elsewhere(self, **options):
        with begin(self, **options) as tx:
            (found,) = tx.execute(REVISION).fetchone()
            yield tx
            if marked:
                commits, revisions = core_witness.counts(tx)
                moved = tx.execute(REVISION).fetchone()[0] != found
                tx.executemany("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", [
                    (core_witness.COMMITS, str(commits + 1)), (core_witness.REVISIONS, str(revisions + moved))])

    own = dict(core_witness._OWN)
    with monkeypatch.context() as patched:
        patched.setattr(connection.WriterConnection, "transaction", elsewhere)
        patched.setattr(derivation, "committed", lambda *_arguments: None)
        core_witness._OWN.clear()
        try:
            yield
        finally:
            core_witness._OWN.update(own)


def save_row(tx, collection: str, transition: str) -> None:
    """A row's commit as the core leaves it, inside `another_process`: its transaction, its result and the mixed mark."""
    txn = connection.pin_commit(tx) + 1
    tx.execute(
        "INSERT INTO txns(txn_id, transition_id, collection_id, operation, generation_before, generation_after, actor, why, "
        "receipt_json, committed_at, event_hash, commit_seq, store_head_hash) "
        "VALUES (?, ?, 'tides', 'append', ?, ?, 'core', 'saved', '{}', '2026-03-10T09:00:00Z', ?, ?, ?)",
        (txn, transition, txn, txn + 1, transition, txn, transition))
    result = {"terminal": {"leaf_result": {"audit_correlation": transition}},
              "intents": [{"wrote": []}, {"row_saved": collection}], "revision": 1}
    tx.executemany("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", [
        (f"{save_settle.RESULT}{transition}", json.dumps(result)),
        (core_witness.MIXED, str(core_witness.counts(tx)[0] + 1))])


def save_pages(writer, *pages: str, governed: str | None) -> None:  # noqa: F811
    """A save of the core inside `another_process`: ``pages`` in one commit, and the result that names the governed one."""
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(rel, identified(Path(rel).stem)) for rel in pages)))
    with writer.handle.transaction() as tx:
        [[revision]] = tx.execute(REVISION).fetchall()
        result = {"terminal": {}, "intents": [{"wrote": list(pages), "created": [], "governed": governed}], "revision": revision}
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (
            f"{save_settle.RESULT}{save_protocol.new_token()}", json.dumps(result)))


def answer(root: Path) -> None:
    """What any answer does first."""
    with read.snapshot(root, join_request=False):
        pass


def store_thread_looks(root: Path) -> list[float]:
    """Let the store thread look once, and return the times from which that look made its upkeep due."""
    woken: list[float] = []
    store = SimpleNamespace(_publisher=None, root=root.resolve())
    store._tell_followers = lambda: runtime.CollectionStoreRuntime._tell_followers(store)
    store._note_commit = lambda: runtime.CollectionStoreRuntime._note_commit(store)
    runtime.StoreServer._follow_core(SimpleNamespace(
        root=store.root, runtime=store, _idle_released=lambda: False, _wake_ticks=woken.append))
    return woken


def names(root: Path) -> set[str]:
    view = artifact_census.published_view(root)
    return set() if view is None else {
        rel for part in (view.base, view.overlay) if part for paths in part.by_path.values() for rel in paths}


def test_a_commit_of_the_core_adds_its_page_to_the_published_census(followed, writer, monkeypatch):  # noqa: F811
    """A census that lacks the new page lets a reply name it to a caller from whom it is withheld. A census that
    is withdrawn for each save of the core instead costs a walk of the vault for each."""
    root, dropped = followed
    with another_process(monkeypatch, marked=True):
        write.commit(writer, put(PAGE.format("Tide table"), page("Tide table")))
    answer(root)
    assert PAGE.format("Tide table") in names(root)
    assert dropped == []


def test_following_a_commit_of_several_pages_reads_only_their_rows(stored, writer, monkeypatch):  # noqa: F811
    """Defect: from three changed pages on, the read of their titles went over the row of every page of the vault."""
    paths = [PAGE.format(title) for title in ("Ebb", "Flood", "Neap", "Spring")]
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
        write.PagePut(path, page(Path(path).stem)) for path in paths)))
    plans: list[str] = []
    found: dict[str, str | None] = {}
    monkeypatch.setattr(foreign_commits.resident_catalogue, "patch", lambda *call: found.update(call[3]))
    monkeypatch.setattr("evermatter.find.on_store_commit", lambda *_call: None)
    with contextlib.closing(connection.open_reader(connection.store_path(stored), governed=False)) as conn:
        def execute(sql, values=()):
            plans.extend(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}", values))
            return conn.execute(sql, values)

        foreign_commits._move_resolvers(stored, SimpleNamespace(execute=execute), ("", 1), ("", 2),
                                        [(number, 2, path, "put", None) for number, path in enumerate(paths)])
    assert set(found) == set(paths)
    assert plans and not [step for step in plans if "in_vault=?" in step]


def test_a_commit_of_the_core_makes_the_upkeep_of_the_store_due(followed, writer, monkeypatch):  # noqa: F811
    """Catches classes and views of a save by the core that wait for an idle store's next look, half a minute later. Until
    then a reader with limited access misses what the save changed, and the core leaves the next delete to Python."""
    root, _dropped = followed
    monkeypatch.setitem(save_door._CORES, root.resolve(), Core())
    assert store_thread_looks(root) == []
    with another_process(monkeypatch, marked=True):
        write.commit(writer, put(PAGE.format("Tide table"), page("Tide table")))
    assert len(store_thread_looks(root)) == 1


@pytest.mark.parametrize("beside", ["alone", "a marked commit", "a commit of this service", "a rolled-back save"])
def test_a_commit_that_nobody_marked_drops_the_caches(followed, writer, monkeypatch, beside):  # noqa: F811
    """The sum has to find the unmarked revision among others. Each neighbour is one that a coarser count would
    take for it, and the service would then go on releasing what that commit withheld."""
    root, dropped = followed
    generation = registry._GENERATION
    if beside == "a rolled-back save":
        # It announced the very revision that the other process makes next.
        with monkeypatch.context() as patched, pytest.raises(RuntimeError, match="disk"):
            patched.setattr(writer.handle.release_cache, "committing", lambda: (_ for _ in ()).throw(RuntimeError("disk")))
            write.commit(writer, put(PAGE.format("Lost berth"), page("Lost berth")))
    with another_process(monkeypatch, marked=False):
        write.commit(writer, put(PAGE.format("Tide table"), page("Tide table")))
    if beside == "a marked commit":
        with another_process(monkeypatch, marked=True):
            write.commit(writer, put(PAGE.format("Old berth"), page("Old berth")))
    if beside == "a commit of this service":
        write.commit(writer, put(PAGE.format("Old berth"), page("Old berth")))
    answer(root)
    assert len(dropped) == 1
    assert artifact_census.published_view(root) is None and registry._GENERATION > generation
    answer(root)
    assert len(dropped) == 1, "one unmarked commit empties the caches once"


def test_python_results_do_not_spend_the_cores_revision_or_repeat_its_rows(followed, writer):  # noqa: F811
    with writer.handle.transaction() as tx:
        seen = SimpleNamespace(file=1, revision=0, revisions=0, commits=-1)
        now = SimpleNamespace(file=1, revisions=1)
        pending = SimpleNamespace(seen=seen, rows=[], txn=connection.pin_commit(tx))
        transition = "0" * 24
        save_row(tx, "Records/Tides/_collection.md", transition)
        for token, name, by in (("x", "Tide", "core"), ("y", "Wind", "python")):
            path = PAGE.format(name)
            result = {"revision": 1, "by": by, "intents": [{"wrote": [path], "governed": path}]}
            if by == "python":
                result["terminal"] = {"leaf_result": {"audit_correlation": transition}}
                result["intents"].append({"row_saved": "Records/Wind/_collection.md"})
            tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.RESULT + token, json.dumps(result)))
        assert foreign_commits._governed(tx, seen, now) == [PAGE.format("Tide")]
        foreign_commits._follow_rows(tx, pending)
        assert pending.rows == [("Records/Tides/_collection.md", transition, False)]


def test_a_records_commit_of_the_core_is_no_unmarked_one(followed, writer, monkeypatch):  # noqa: F811
    """It raises the core's count and leaves the revision. Taken for a missing one, each saved row costs a walk."""
    root, dropped = followed
    with another_process(monkeypatch, marked=True):
        with writer.handle.transaction() as tx:
            tx.execute("INSERT INTO store_meta(key, value) VALUES ('invented.row', '1')")
        write.commit(writer, put(PAGE.format("Tide table"), page("Tide table")))
    answer(root)
    assert dropped == [] and PAGE.format("Tide table") in names(root)


def test_the_commits_of_this_service_never_drop_its_caches(followed, writer, monkeypatch):  # noqa: F811
    """A service without a core pays for this sum with every save. One missed writer would cost a walk of the
    vault after each of its commits."""
    root, dropped = followed
    for number in range(3):
        write.commit(writer, put(PAGE.format(f"Tide {number}"), page(f"Tide {number}", "See [[Tide 0]].")))
        answer(root)
    commit_pending_pages(root, writer, monkeypatch, 3)
    found = rows(root, REVISION)
    derivation.drain(root.resolve(), writer)
    answer(root)
    assert rows(root, REVISION) > found, "the derivation moved the revision"
    with writer.handle.transaction() as tx:
        rederive.record_overlay_change(tx, tx.execute(REVISION).fetchone()[0])
    found = rows(root, REVISION)
    assert rederive.settle(root, writer) == rederive.ADVANCED
    answer(root)
    assert rows(root, REVISION) > found, "the registry pass moved the revision"
    assert dropped == []


def test_a_followed_commit_reaches_the_due_state_queue_with_its_point(followed, writer, monkeypatch):  # noqa: F811
    """An item without its point reads as a lost update, so the next start rebuilds the whole projection. A page whose
    observation is not offered stays out of the count that asks for its record. The core stops before it answers here, so
    only the store says that it saved a row. The point covers that row, and no later start would find its due item."""
    root, _dropped = followed
    observed, during = [], []
    # Force publication between separate items, even on a fast drainer.
    monkeypatch.setattr(due_state_queue, "ROUND_ITEMS", 1)

    def observe(*delta):
        during.append(projection.reaches)
        observed.append(delta)

    monkeypatch.setattr(due_state, "apply_observation_write_delta", lambda _root, **delta: observe(delta["path"], delta["terms"]))
    row = ("Records/Tides/_collection.md", "0" * 24)
    monkeypatch.setattr(due_state, "apply_saved_row", due_state._queued(
        lambda _root, collection, transition, manifest_written: observe(collection, transition, manifest_written)))
    due_state.reconcile(root)  # without a projection the drainer applies nothing
    due_state_queue.start(root)
    projection = due_state_queue._held(root)
    try:
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.publishes and not projection.lost, timeout=60)
            before = projection.reaches
        with another_process(monkeypatch, marked=True):
            save_pages(writer, PAGE.format("Tide table"), governed=PAGE.format("Tide table"))
            with writer.handle.transaction() as tx:
                save_row(tx, *row)
        answer(root)
        store_thread_looks(root)
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.done == projection.next_seq, timeout=30)
        assert observed == [(PAGE.format("Tide table"), ["Tide table"]), (*row, False)]
        assert during == [before, before], "a restart would skip work the projection had not applied"
        assert projection.covered.audit == rows(root, "SELECT max(seq) FROM store_audit")[0][0]
        assert projection.covered.txn > before.txn
        assert projection.unstamped == 0
    finally:
        due_state_queue.stop(root)


def test_an_exported_pack_offers_nothing_due_for_the_pages_of_this_service(followed, writer, monkeypatch):  # noqa: F811
    """The export saves no page. An item for the page that this service saved before it would say that its due step is done,
    and a process that stopped before that step would lose it."""
    root, _dropped = followed
    offered = []
    monkeypatch.setattr(due_state_queue, "offer", lambda _root, _apply, *, points=None, **_more: (
        offered.append(points) if not isinstance(points, due_state_queue.Batch) else points.steps.append(_apply)) or True)
    write.commit(writer, put(PAGE.format("Tide table"), page("Tide table")))
    offered.clear()
    with another_process(monkeypatch, marked=True), writer.handle.transaction() as tx:
        tx.execute("INSERT INTO store_meta(key, value) VALUES ('invented.export', '1')")
    answer(root)
    store_thread_looks(root)
    assert offered == [] and not foreign_commits.unoffered(root, writer.connection)
    with another_process(monkeypatch, marked=True):
        write.commit(writer, put(PAGE.format("Reef chart"), page("Reef chart")))
    answer(root)
    store_thread_looks(root)
    assert len(offered) == 1, "a page of the core is still offered"


LOG, INDEX = "Knowledge Base/log.md", "Knowledge Base/index.md"
TIDE, REEF, SOURCE = PAGE.format("Tide table"), PAGE.format("Reef chart"), "Knowledge Base/Sources/Articles/Pilot book.md"


@pytest.mark.parametrize(("saves", "counted"), [
    pytest.param([([TIDE, LOG], TIDE)], [TIDE], id="an observation"),
    pytest.param([([TIDE, LOG, INDEX], TIDE)], [TIDE], id="a new note"),
    pytest.param([([TIDE, REEF, SOURCE, LOG], TIDE)], [TIDE], id="a note that supersedes another"),
    pytest.param([([SOURCE, INDEX, LOG], SOURCE)], [SOURCE], id="a recap or a source"),
    pytest.param([([SOURCE, INDEX, LOG], None)], [], id="evidence"),
    pytest.param([([TIDE, LOG], TIDE), ([TIDE, LOG], TIDE)], [TIDE, TIDE], id="one page twice"),
    pytest.param([([TIDE, LOG], TIDE), ([SOURCE, LOG], None), ([REEF, LOG], REEF)], [TIDE, REEF], id="evidence between notes"),
])
def test_a_save_of_the_core_counts_as_one_write_whatever_pages_it_wrote(followed, writer, monkeypatch, saves, counted):  # noqa: F811
    """Python hands only the page of the save to its due state, which counts it, and refreshes no log or index with it. A
    follower that counts the pages of the commit makes one save two writes, and the share of saves that had something due
    is then wrong. The pages beside it still have to be refreshed, because the core's commit is all that names them. They
    leave the artifact roles alone, as Python's do: a delta of a long log can miss its time limit, and that withdraws the
    roles of every page."""
    root, _dropped = followed
    refreshed, reviewed, observed = [], [], []
    monkeypatch.setattr(artifact_role_state, "apply_delta", lambda _root, path, _page, *, families: reviewed.append(path))
    refresh = due_state.refresh_after_writes
    monkeypatch.setattr(due_state, "refresh_after_writes", lambda _root, writes, **options: (
        refreshed.extend(write.path for write in writes), refresh(_root, writes, **options)))
    monkeypatch.setattr(due_state, "refresh_after_rows", lambda _root, _rows, *, points: None)
    monkeypatch.setattr(
        due_state, "apply_observation_write_delta", lambda _root, **delta: observed.append(delta["path"]))
    due_state.reconcile(root)
    before = due_state.emission_ledger(root)["writes"]
    due_state_queue.start(root)
    projection = due_state_queue._held(root)

    def written() -> int:
        """The writes that are counted once the store thread looked, and the drainer applied what it offered."""
        answer(root)
        store_thread_looks(root)
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.done == projection.next_seq, timeout=30)
        return due_state.emission_ledger(root)["writes"] - before

    try:
        # The projection has no covered points yet, so the start rebuilds it.
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.publishes and not projection.lost, timeout=60)
        with another_process(monkeypatch, marked=True):
            for pages, governed in saves:
                save_pages(writer, *pages, governed=governed)
            # A row has a step of its own, and its result writes no page.
            with writer.handle.transaction() as tx:
                save_row(tx, "Records/Tides/_collection.md", "0" * 24)
        assert written() == len(counted)
        assert set(refreshed) == {rel for pages, _governed in saves for rel in pages}
        assert sorted(reviewed) == sorted(set(counted))
        assert observed == [rel for rel in dict.fromkeys(counted) if rel != SOURCE]
        with another_process(monkeypatch, marked=True):
            save_pages(writer, REEF, LOG, governed=REEF)
        assert written() == len(counted) + 1, "the second look counts its own save alone"
        refreshed.clear()
        with another_process(monkeypatch, marked=True):
            save_pages(writer, LOG, governed=REEF)  # the page keeps its text while its relations change
        assert (written(), {*refreshed}) == (len(counted) + 2, {REEF, LOG}), "its commit names no such page in the audit log"
    finally:
        due_state_queue.stop(root)


def test_a_commit_that_nobody_marked_counts_as_no_write_here(followed, writer, monkeypatch):  # noqa: F811
    """Whoever made it counted it. Its pages are refreshed, because this service knows nothing of them."""
    root, _dropped = followed
    due_state.reconcile(root)
    before = due_state.emission_ledger(root)["writes"]
    refreshed = []
    refresh = due_state.refresh_after_writes
    monkeypatch.setattr(due_state, "refresh_after_writes", lambda _root, writes, **options: (
        refreshed.extend(write.path for write in writes), refresh(_root, writes, **options)))
    with another_process(monkeypatch, marked=False):
        write.commit(writer, put(TIDE, identified("Tide table")))
    answer(root)
    store_thread_looks(root)
    assert refreshed == [TIDE]
    assert due_state.emission_ledger(root)["writes"] == before


def test_a_saved_row_of_the_core_reaches_what_follows_the_collection_store(followed, writer, monkeypatch):  # noqa: F811
    """The index of the words of rows starts its next pass when a commit is told. A row that only the core saved would
    stay out of a search until this service itself writes a row."""
    root, _dropped = followed
    told = []
    monkeypatch.setattr(runtime, "_FOLLOWERS", [told.append])
    monkeypatch.setattr(due_state, "refresh_after_rows", lambda _root, _rows, *, points: None)
    with another_process(monkeypatch, marked=True), writer.handle.transaction() as tx:
        save_row(tx, "Records/Tides/_collection.md", "0" * 24)
    answer(root)
    store_thread_looks(root)
    assert told == [root.resolve()]


@pytest.mark.parametrize("ends", ["the service is killed", "the service closes", "the look fails and it closes"])
def test_a_save_of_this_service_does_not_cover_a_core_commit_that_is_not_offered(followed, writer, monkeypatch, ends):  # noqa: F811
    """The core commits, and before the store thread looks, a save of this service queues its own item. An item whose
    point covers the core's commit too tells the next start that the projection holds it. That start then rebuilds
    nothing, and the due item of the core's page is missing until a later rebuild, with no sign of it."""
    root, _dropped = followed
    # A queue that the limit cuts off at its close reports a lost item too, and here only the point may decide.
    monkeypatch.setattr(due_state_queue, "STOP_SECONDS", 60.0)
    due_state.reconcile(root)
    due_state_queue.start(root)
    applied, projection = [], due_state_queue._held(root)
    try:
        # The projection has no covered points yet, so the start rebuilds it, and until then it says "lost" by itself.
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.publishes and not projection.lost, timeout=60)
        with another_process(monkeypatch, marked=True):
            write.commit(writer, put(PAGE.format("Tide table"), identified("Tide table")))
        write.commit(writer, put(PAGE.format("Reef chart"), identified("Reef chart")))
        with monkeypatch.context() as patched:
            patched.setattr(due_state_queue, "_store_thread_points",
                            lambda root: due_state_queue._offered_points(root, writer.connection))
            assert due_state_queue.offer(root, lambda: applied.append("Reef chart"))
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.saved == 1, timeout=30)
        assert applied == ["Reef chart"]
        if ends != "the service is killed":
            with monkeypatch.context() as patched:
                patched.setitem(save_door._CORES, root.resolve(), Core())
                if ends == "the look fails and it closes":
                    patched.setattr(foreign_commits, "look", lambda _root: 1 / 0)
                store_thread_looks(root)
            due_state_queue.stop(root)
        _points, lost = due_state_queue._start_check(root)
        assert lost is (ends != "the service closes")
    finally:
        due_state_queue.stop(root)


def test_what_is_due_covers_no_core_commit_whose_items_are_not_in(followed, writer, monkeypatch):  # noqa: F811
    """A recall straight after a save of the core would say that nothing is due on the saved page, because the list that
    it was given claims to know the save. It has to wait, or to name the older commit, and the engine then refuses."""
    root, _dropped = followed
    last = "SELECT max(seq) FROM store_audit"
    monkeypatch.setattr(runtime, "between_turns", lambda _root: True)  # no store thread runs here
    due_state.reconcile(root)
    due_state_queue.start(root)
    projection, during = due_state_queue._held(root), []
    refresh = due_state.refresh_after_writes

    def halfway(*arguments, **options):
        during.append(due_state_queue.published(root))
        refresh(*arguments, **options)

    def covers() -> int | None:
        held = due_state_queue.published(root)
        return None if held is None else held[1].audit

    try:
        with projection.lock:
            assert projection.lock.wait_for(lambda: projection.publishes and not projection.lost, timeout=60)
        monkeypatch.setattr(due_state_queue, "SETTLE_SECONDS", 30.0)
        [[before]] = rows(root, last)
        assert covers() == before
        with another_process(monkeypatch, marked=True):
            write.commit(writer, put(PAGE.format("Tide table"), identified("Tide table")))
        monkeypatch.setattr(due_state_queue, "SETTLE_SECONDS", 0.05)
        assert covers() == before < rows(root, last)[0][0]
        monkeypatch.setattr(due_state, "refresh_after_writes", halfway)
        store_thread_looks(root)
        assert [held[1].audit for held in during] == [before]
        monkeypatch.setattr(due_state_queue, "SETTLE_SECONDS", 30.0)
        assert covers() == rows(root, last)[0][0]
    finally:
        due_state_queue.stop(root)


def test_a_store_that_cannot_be_read_is_asked_ever_more_rarely(monkeypatch):
    """Catches a recall that takes a new snapshot each millisecond of its wait while the store gives none."""
    now, looks = [0.0], []
    clock = SimpleNamespace(monotonic=lambda: now[0], sleep=lambda seconds: now.append(now.pop() + seconds))
    monkeypatch.setattr(due_state_queue, "time", clock)
    monkeypatch.setattr(due_state_queue, "_snapshot_points", lambda _root, **_offered: looks.append(now[0]))
    assert due_state_queue._Projection.settled(SimpleNamespace(root=Path("unread")), due_state_queue.SETTLE_SECONDS) is None
    assert 1 < len(looks) <= 10, looks


@pytest.mark.parametrize("created", [True, False])
def test_a_page_that_the_core_created_has_its_question_whose_it_is_opened(followed, writer, monkeypatch, created):  # noqa: F811
    """The ledger is the only record that the question exists. Taken for advice and left out with it, the question
    waits until the daily rotation reaches the page, and never comes where that is off."""
    root, _dropped = followed
    tide = PAGE.format("Tide table")
    due_state.reconcile(root)
    with another_process(monkeypatch, marked=True):
        write.commit(writer, put(tide, identified("Tide table").replace(b"---\n", b"---\nproject: harbour\n", 1)))
    # A store turn can finish the page delta before the request worker asks the question.
    due_state.refresh_after_writes(root, [due_state.PageWrite(tide)], governed=(tide,))
    assert tide not in due_state.load(root)["categories"].get("ownership_review", {})
    writes = due_state.emission_ledger(root)["writes"]
    reply = save_protocol.SaveReply(
        save_protocol.SAVED, None, terminal={"path": tide, "leaf_result": {}},
        intents=[{"wrote": [tide], "created": [tide] if created else [], "advice_skipped": ["ownership"]}])

    def follow() -> None:
        writer_lease._ACTIVE_MUTATION_TRACE.set(("a-request", "create_note", "none"))
        save_door.follow_saved(root, reply)

    contextvars.copy_context().run(follow)
    page_id = memory_refs.read_identity(find_corpus.parse_page(root / tide, 0, root).frontmatter).id
    assert list(ownership_rotation.asked(root)) == ([page_id] if created else [])
    assert (tide in due_state.load(root)["categories"].get("ownership_review", {})) is created
    assert due_state.emission_ledger(root)["writes"] == writes


@pytest.mark.parametrize("linked", [
    "for the first time", "before the save too", "while no corpus is at hand",
    "for the first time, and names take long", "before, and names take long"])
def test_a_name_without_a_page_that_a_core_save_links_is_offered(followed, writer, monkeypatch, linked):  # noqa: F811
    """The core asks nobody whether a name deserves a page, so a question that the door drops is lost, and one without a
    record cannot be dismissed. A page that linked the name before would ask again at each edit. Without a corpus the
    reply must say that advice is missing, or it passes for one with nothing to ask.

    It is the first save after a pause, so the reply reminds, which no later save would. It waits for its names together,
    and only for a short time."""
    root, _dropped = followed
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    tide = PAGE.format("Tide table")
    write.commit(writer, put(tide, page("Tide table")))
    if linked != "while no corpus is at hand":
        semantic_contract.warm_corpus_context(root)
    with another_process(monkeypatch, marked=True):
        write.commit(writer, put(tide, page("Tide table", "See the [[Lantern ferry]].")))
    terminal = {"_terminal": "exomem.mutation-terminal", "version": 1, "ok": True, "state": "committed", "path": tide,
                "leaf_result": {"path": tide, "semantic": {"kept": True}}}
    said = {"wrote": [tide], "created": [], "page_ref": REFERENCE, "advice_skipped": ["ownership"],
            "named_before": ["lantern ferry"] if linked == "before the save too" else []}
    if linked == "before, and names take long":
        del said["named_before"]  # as the engine says of a save that links no new name
    scan, scans, is_slow = capture_sweep._registry_index, [], linked.endswith("take long")
    if not is_slow:
        monkeypatch.setattr(save_door, "NAMES_SECONDS", 60.0)  # a busy machine must not leave a name out

    def scanned(*asked):
        scans.append(asked)
        if is_slow:
            time.sleep(2 * save_door.NAMES_SECONDS)
            request_budget.checkpoint()
        return scan(*asked)

    monkeypatch.setattr(capture_sweep, "_registry_index", scanned)
    reply = save_protocol.SaveReply(save_protocol.SAVED, None, terminal=terminal, intents=[said])

    def answered() -> dict:
        writer_lease._ACTIVE_MUTATION_TRACE.set(("a-request", "edit_note", "none"))
        with write_advice.collecting(root) as collector:
            run = write_advice.Run(collector, save_door.follow_saved(root, reply))
            run.before()
            with read.snapshot(root):
                run.inside()
        return run.merged(with_due=True)

    given = contextvars.copy_context().run(answered)
    reminder = given["leaf_result"]["semantic"].pop("capture_sweep")
    is_ready = linked in ("for the first time", "before the save too")
    assert (reminder["boundary"], reminder["written_recently"], reminder.get("unpaged_mentions", [])) == (
        capture_sweep.BOUNDARY_QUIET_INTERVAL, [REFERENCE], ["Lantern ferry"] * is_ready)
    offered = given["leaf_result"]["semantic"].pop("undeclared_referents", {"names": []})["names"]
    recorded = [row["family"] for row in review_state.ReviewStateStore(root).load()["surfaced"].values()]
    is_new = linked == "for the first time"
    assert not is_slow or len(scans) == 1, "advice that comes after the limit starts no other scan"
    assert [(name["name"], name["origin"]) for name in offered] == [("Lantern ferry", tide)] * is_new
    assert recorded == ["undeclared_referents"] * is_new
    assert given["_worker_advice_unavailable"] == write_advice.ADVICE_SKIPPED
    assert given["leaf_result"] == terminal["leaf_result"]


def test_no_number_of_core_saves_makes_a_page_save_wait_for_a_whole_build(followed, writer, monkeypatch):  # noqa: F811
    """A page save on the store thread refuses as warming where the corpus is more than a page delta behind, until a build
    of the whole vault ends. No resolver is resident here, as after a start without a recall."""
    root, _dropped = followed
    worker_writes(monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setattr(semantic_contract, "_PAGE_DELTA_LIMIT", 2)
    semantic_contract.warm_corpus_context(root)
    for name in ("Tide table", "Reef chart", "Old berth", "Tide table"):
        with another_process(monkeypatch, marked=True):
            write.commit(writer, put(PAGE.format(name), page(name, f"See [[Reef chart]], {uuid.uuid4()}.")))
        answer(root)
    monkeypatch.setattr(runtime, "on_store_thread", lambda _root: True)
    followed_corpus = semantic_contract.build_corpus_context(root)
    monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
    assert followed_corpus.as_dict() == semantic_contract.build_corpus_context(root).as_dict()


def test_another_store_file_with_fitting_numbers_drops_the_caches(followed):
    """A restored store can stand at the revision that the caches hold, and hold other pages."""
    root, dropped = followed
    path = connection.store_path(root)
    copy = path.with_name("copy")
    shutil.copyfile(path, copy)
    kept = foreign_commits._FOLLOWED[root.resolve()].seen
    os.replace(copy, path)
    with connection.open_reader(path) as reader:
        reader.execute("BEGIN")
        foreign_commits.notice(root, reader, kept.revision)
    assert len(dropped) == 1


class Core:
    """A core that answers `close`, keeps silent, or cannot even be killed."""

    def __init__(self, *, silent: bool = False, immortal: bool = False) -> None:
        self.silent, self.immortal, self.told = silent, immortal, []

    def close(self) -> None:
        self.told.append("close")
        if self.silent:
            raise save_door.CoreSilent

    def kill(self) -> None:
        self.told.append("kill")
        if self.immortal:
            raise OSError("no such right")


@pytest.fixture
def fixed_sqlite(monkeypatch):
    monkeypatch.setattr(connection, "wal_reset_fixed", lambda *_version: True)


@pytest.fixture
def root(tmp_path, monkeypatch, fixed_sqlite):
    monkeypatch.setitem(foreign_commits._FOLLOWED, tmp_path.resolve(), foreign_commits._Followed(tmp_path, set()))
    yield tmp_path
    save_door._CORES.clear()


def test_a_core_may_not_commit_to_a_store_that_nobody_follows(tmp_path, fixed_sqlite):
    """Its commit would change what is withheld, and this process's caches would go on releasing it."""
    with pytest.raises(connection.CollectionStoreError, match="does not follow"):
        save_door.serve(tmp_path, Core())
    assert not save_door.serving(tmp_path)


@pytest.mark.parametrize(("core", "told"), [(Core(), ["close"]), (Core(silent=True), ["close", "kill"])])
def test_an_exclusive_window_waits_until_the_core_is_gone(root, core, told):
    """A core that still holds a connection would write to the store file that the window replaces."""
    save_door.serve(root, core)
    with save_door.window(root):
        assert core.told == told
        assert not save_door.serving(root)
        with pytest.raises(connection.CollectionStoreError, match="exclusive window"):
            save_door.serve(root, Core())
    save_door.serve(root, Core())


def test_a_core_that_can_be_neither_closed_nor_killed_refuses_the_window(root):
    save_door.serve(root, Core(silent=True, immortal=True))
    with pytest.raises(connection.CollectionStoreError, match="could not be stopped"), save_door.window(root):
        raise AssertionError("the window opened beside a live core")
    assert save_door.serving(root)


@pytest.mark.parametrize(("version", "fixed"), [
    ((3, 44, 5), False), ((3, 44, 6), True), ((3, 45, 9), False), ((3, 50, 6), False), ((3, 50, 7), True),
    ((3, 51, 2), False), ((3, 51, 3), True), ((3, 53, 1), True)])
def test_a_second_writer_needs_a_sqlite_with_the_wal_reset_fix(tmp_path, version, fixed):
    """https://sqlite.org/wal.html names the releases. Any other one can damage a store that two processes write."""
    assert connection.wal_reset_fixed(version) is fixed
    if fixed:
        connection.check_second_writer_sqlite(version)
    else:
        with pytest.raises(connection.CollectionStoreUnavailable, match="sqlite_version") as refused:
            connection.check_second_writer_sqlite(version)
        assert "Saves go on without it" in refused.value.remediation


def test_a_derivation_gives_its_turn_to_a_waiting_core_and_keeps_its_work_due(
    followed, writer, monkeypatch, fixed_sqlite,  # noqa: F811
):
    """The core gives up after a quarter of a second, so a derivation that finished its batch first would send
    each save to Python. One that counted the rollback as a failure would back its pages off and then hold them."""
    import fcntl  # Windows has no such module, and the other tests here run there

    root = followed[0].resolve()
    commit_pending_pages(root, writer, monkeypatch, 4)
    due = "SELECT path, attempts, retry_at, failed_code FROM store_derivation_queue ORDER BY path"
    before = rows(root, due)
    assert len(before) >= 4
    save_door.serve(root, Core())
    lock = writer_lease.active_manager()._mutation_coordinator_for(root).lock_path
    waits, asked = [], derivation._give_way

    def raised(*arguments):
        between = asked(*arguments)

        def pages():
            if not waits:
                waits.append(os.open(lock.with_name(f"{lock.stem}.waiters.lock"), os.O_RDWR | os.O_CREAT, 0o600))
                fcntl.flock(waits[0], fcntl.LOCK_SH)
                time.sleep(0.2)  # the probe's answer may be one poll old
            between()

        return pages

    monkeypatch.setattr(derivation, "_give_way", raised)
    try:
        derivation.drain(root, writer, deadline=time.monotonic() + 30)
        assert waits, "the derivation reached a second page"
        assert not writer.connection.in_transaction
        assert rows(root, due) == before
        assert derivation.owed_in(root) > 0, "the derivation leaves the core its turn before it asks again"
    finally:
        os.close(waits[0])
        save_door._CORES.clear()
    time.sleep(0.2)
    derivation.drain(root, writer)
    assert rows(root, due) == []
