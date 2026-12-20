"""The catalogue read model's generations, page IDs, follower, bulk load and switch.

OpenSpec serve-recall-from-a-catalogue-read-model, tasks 1.2 to 1.5 and 1.13. The vault is the migration
suite's vault in store mode, with the store thread's writer bound, so a commit derives its rows on the
committing thread and wakes the follower as a store commit does in a service.
"""

from __future__ import annotations

import sqlite3
import threading
import uuid
from collections import Counter
from contextlib import closing
from dataclasses import replace

import pytest
from test_context_catalogue import _built
from test_governance_egress import write_broken_policy
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_served import call as store_call
from test_vault_store_served import commit as store_commit
from test_vault_store_served import store_thread
from test_vault_store_write_path import served  # noqa: F401

from evermatter import catalogue_read_model as crm
from evermatter import commands, context_catalogue, context_views, working_set
from evermatter.collection_store import connection, preview, runtime
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import read, write

pytestmark = pytest.mark.timeout(300)

NOTES = "Knowledge Base/Notes"
GAMMA = f"{NOTES}/Gamma.md"
DELTA = f"{NOTES}/Delta.md"


def page(title: str, line: str = "The harbour master logs each ferry.") -> bytes:
    return f"---\ntitle: {title}\ntype: note\n---\n# {title}\n\n{line}\n".encode()


def commit(writer, **operations):  # noqa: F811
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", **operations))


def put(writer, path, body):  # noqa: F811
    commit(writer, puts=(write.PagePut(path, body),))


@pytest.fixture
def engine():
    """The pure install exercises Python. The wheel job runs the same cases against the core."""
    from evermatter import catalogue_native

    return crm.NATIVE if catalogue_native.companion() is not None else crm.PYTHON


@pytest.fixture
def model_vault(served, monkeypatch, engine):  # noqa: F811
    """The served vault with its context catalogue built and the read model switched on."""
    _built(served)
    monkeypatch.setenv(crm.ENV, engine)
    crm.reset()
    yield served
    crm.reset()


def settled(root):
    assert crm.settle(root), "the follower caught up"
    model = crm._vault(root).model
    assert model is not None
    return model


def live_rows(model):
    """Each live path's row, without the sequence that last changed it: what a request reads."""
    return {path: replace(model.page(path), changed=0) for path in model.ids if model.page_id(path) is not None}


def answer(root):
    """A keyword recall's leads, which every fallback must leave as today's path gives them."""
    hits = commands.op_ask_memory(root, query="ferry tide", mode="keyword", scope="kb-only", graph=False)["hits"]
    return [(hit.get("path"), hit.get("title")) for hit in hits]


def activation(root):
    """An activation packet without its continuity thread, which is new on every call."""
    packet = dict(commands.op_activate_context(root, turn="Which ferry does the lighthouse keeper log?"))
    packet.pop("continuity", None)
    return packet


# -- 1.2 generations and the swap --------------------------------------------- #


def test_a_pinned_generation_stays_whole_while_the_follower_publishes_the_next(model_vault, writer, monkeypatch):  # noqa: F811
    # Small chunks, so the vault's pages span several of them and the swap must share the ones it left.
    monkeypatch.setattr(crm, "CHUNK", 2)
    crm.reset()
    before = settled(model_vault)
    assert crm.pin(model_vault) is before
    held = (before.generation, before.sequence, list(before.pages), dict(before.ids.items()))
    seen = []
    stop = threading.Event()

    def read():
        while not stop.is_set():
            model = crm._vault(model_vault).model
            seen.append((model.sequence, len(model.ids), sum(1 for _ in model.pages)))

    reader = threading.Thread(target=read)
    reader.start()
    try:
        put(writer, GAMMA, page("Gamma"))
        after = settled(model_vault)
    finally:
        stop.set()
        reader.join()

    # The commit and its derivation may publish one generation each; the pinned one is older than both.
    assert after.sequence > before.sequence
    assert (before.generation, before.sequence, list(before.pages), dict(before.ids.items())) == held
    assert GAMMA not in before.ids and after.page(GAMMA).live
    assert after.generation.audit_point > before.generation.audit_point
    # Every chunk that the new page did not land in is the same object in both generations.
    assert all(a is b for a, b in zip(before.pages.chunks[:-1], after.pages.chunks[:-1], strict=False))
    # A reader saw one generation or the other, each with as many rows as it holds IDs.
    assert {(sequence, ids) for sequence, ids, rows in seen if ids == rows} == {
        (sequence, ids) for sequence, ids, _rows in seen
    }
    assert crm.pin(model_vault) is after


def test_a_replica_adopted_at_the_same_head_starts_a_bulk_load(model_vault, writer):  # noqa: F811
    before = settled(model_vault)
    loads = crm.status(model_vault)["bulk_loads"]
    # Adoption writes a new instance ID and no page: the head stays where it was.
    writer.connection.execute(
        "UPDATE store_meta SET value = ? WHERE key = 'instance_id'", (str(uuid.uuid4()),)
    )
    assert crm.pin(model_vault) is None
    after = settled(model_vault)

    assert crm.status(model_vault)["bulk_loads"] == loads + 1
    assert after.generation.identity[0] == before.generation.identity[0]
    assert after.generation.identity[1] != before.generation.identity[1]
    assert after.generation.audit_point == before.generation.audit_point
    assert (after.sequence, after.epoch) == (1, before.epoch + 1)
    assert live_rows(after) == live_rows(before)


# -- 1.3 page IDs, tombstones and compaction ---------------------------------- #


def test_saved_pages_keep_their_ids_through_renames_deletes_and_restores_and_compact_at_a_quarter(
    model_vault, writer  # noqa: F811
):
    put(writer, GAMMA, page("Gamma"))
    gamma = settled(model_vault).page_id(GAMMA)
    put(writer, GAMMA, page("Gamma", "The ferry calls twice on market days."))
    assert settled(model_vault).page_id(GAMMA) == gamma

    commit(writer, moves=(write.PageMove(GAMMA, DELTA),))
    moved = settled(model_vault)
    delta = moved.page_id(DELTA)
    assert moved.page_id(GAMMA) is None and moved.ids[GAMMA] == gamma
    assert delta is not None and delta != gamma
    assert moved.tombstones == 1

    commit(writer, deletes=(write.PageDelete(DELTA),))
    assert settled(model_vault).page_id(DELTA) is None
    put(writer, GAMMA, page("Gamma"))
    restored = settled(model_vault)
    assert restored.page_id(GAMMA) == gamma
    assert restored.tombstones == 1
    epoch = restored.epoch

    # Pages that come and go until tombstones reach a quarter of the IDs.
    added = 0
    while crm.status(model_vault)["compactions"] == 0:
        path = f"{NOTES}/Passing {added}.md"
        put(writer, path, page(f"Passing {added}"))
        commit(writer, deletes=(write.PageDelete(path),))
        settled(model_vault)
        added += 1
        assert added < 128, "compaction ran"
    compacted = crm._vault(model_vault).model
    assert (compacted.epoch, compacted.tombstones) == (epoch + 1, 0)
    assert len(compacted.ids) == compacted.live_pages()

    # The compacted epoch holds what a fresh load of the same state holds.
    crm.reset()
    assert live_rows(settled(model_vault)) == live_rows(compacted)


def test_a_vault_past_its_tombstone_bound_serves_todays_path_until_the_compaction_publishes(
    model_vault, writer, monkeypatch  # noqa: F811
):
    expected = answer(model_vault)
    monkeypatch.setattr(crm, "_compact", lambda state, model: None)
    index = 0
    while not settled(model_vault).past_tombstone_bound():
        path = f"{NOTES}/Passing {index}.md"
        put(writer, path, page(f"Passing {index}"))
        commit(writer, deletes=(write.PageDelete(path),))
        index += 1
        assert index < 128

    assert crm.pin(model_vault) is None
    assert answer(model_vault) == expected
    assert crm.status(model_vault)["fallbacks"][crm.TOMBSTONE_BOUND] >= 1


# -- 1.4 the follower ----------------------------------------------------------- #


def test_one_saved_page_builds_the_next_generation_from_that_page_alone(model_vault, writer, monkeypatch):  # noqa: F811
    before = settled(model_vault)
    loads = crm.status(model_vault)["bulk_loads"]
    read = []
    rows, held = crm._lexical_rows, crm._store_held
    monkeypatch.setattr(crm, "_lexical_rows", lambda conn, paths: read.append(paths) or rows(conn, paths))
    monkeypatch.setattr(crm, "_store_held", lambda conn, paths: read.append(paths) or held(conn, paths))
    vault_state = crm._vault(model_vault)
    vault_state.idle.clear()

    # The commit itself wakes the follower: nothing here asks it to.
    put(writer, GAMMA, page("Gamma"))
    assert vault_state.idle.wait(30)
    after = vault_state.model

    assert after.sequence == before.sequence + 1
    assert crm.status(model_vault)["bulk_loads"] == loads
    assert after.changed == {GAMMA}
    assert read == [frozenset({GAMMA})] * 2
    assert {path for path, row in live_rows_with_stamp(after).items() if row.changed == after.sequence} == {GAMMA}


def test_a_managed_save_advances_the_activation_index_from_the_followers_paths(
    model_vault, writer, monkeypatch,  # noqa: F811
):
    from evermatter import find_corpus, working_set_index, working_set_runtime

    root = model_vault
    index = working_set_index.WorkingSetIndex(root)
    index.rebuild()
    before = settled(root)
    observed = []
    whole = []
    delta = crm.activation_delta
    listing = find_corpus.corpus_paths
    catalogue = working_set_index.WorkingSetIndex._stored_catalogue

    def consume(*args):
        found = delta(*args)
        observed.append(found)
        return found

    monkeypatch.setattr(crm, "activation_delta", consume)
    monkeypatch.setattr(working_set_runtime, "_managed", lambda: True)
    monkeypatch.setattr(find_corpus, "corpus_paths", lambda *a, **kw: whole.append("listing") or listing(*a, **kw))
    monkeypatch.setattr(
        working_set_index.WorkingSetIndex, "_stored_catalogue",
        lambda self, conn: whole.append("catalogue") or catalogue(self, conn),
    )
    state = crm._vault(root)
    state.idle.clear()
    put(writer, GAMMA, page("Gamma"))
    assert state.idle.wait(30)
    working_set_runtime.join_builds(root)

    assert state.model.generation.audit_point > before.generation.audit_point
    assert (state.model.generation.audit_point, frozenset({GAMMA})) in observed
    assert whole == []
    assert index.freshness_stamp() == working_set_runtime.name_lookup_stamp(read.recall_checkpoint(root, "kb"))



def test_a_save_during_the_index_pass_leaves_one_rerun_at_the_newest_stamp(
    model_vault, writer, monkeypatch,  # noqa: F811
):
    """A save that publishes while the slot runs the index pass must not be lost, and must not queue one pass each."""
    from evermatter import working_set_index, working_set_runtime

    root = model_vault
    working_set_index.WorkingSetIndex(root).rebuild()
    settled(root)
    monkeypatch.setattr(working_set_runtime, "_managed", lambda: True)
    monkeypatch.setenv(working_set_runtime.WARM_COALESCE_ENV, "0.5")
    warm = working_set_runtime._warm_index
    entered, release, stamps = threading.Event(), threading.Event(), []

    def held_first(vault_root, stamp, stop):
        stamps.append(stamp)
        if len(stamps) == 1:
            entered.set()
            assert release.wait(30)
        return warm(vault_root, stamp, stop)

    monkeypatch.setattr(working_set_runtime, "_warm_index", held_first)
    state = crm._vault(root)
    state.idle.clear()
    put(writer, GAMMA, page("Gamma"))
    assert entered.wait(30)
    state.idle.clear()
    put(writer, DELTA, page("Delta"))
    assert state.idle.wait(30)
    release.set()
    working_set_runtime.join_builds(root)

    newest = working_set_runtime.name_lookup_stamp(read.recall_checkpoint(root, "kb"))
    assert len(stamps) == 2 and stamps[-1] == newest
    assert working_set_index.WorkingSetIndex(root).freshness_stamp() == newest


def live_rows_with_stamp(model):
    return {path: model.page(path) for path in model.ids if model.page_id(path) is not None}


# -- 1.5 the bulk load ---------------------------------------------------------- #


def test_a_request_during_the_bulk_load_serves_todays_path_with_todays_answer(model_vault, monkeypatch):
    with monkeypatch.context() as control:
        control.setenv(crm.ENV, crm.OFF)
        expected = answer(model_vault)
    loading, release = threading.Event(), threading.Event()
    rows = crm._lexical_rows

    def slow(conn, paths):
        if paths is None:
            loading.set()
            assert release.wait(60)
        return rows(conn, paths)

    monkeypatch.setattr(crm, "_lexical_rows", slow)
    crm.wake(model_vault)
    assert loading.wait(30)
    try:
        assert crm.status(model_vault)["loading"] is True
        assert crm.pin(model_vault) is None
        assert answer(model_vault) == expected
        assert crm.status(model_vault)["fallbacks"][crm.GENERATION_MISMATCH] >= 1
    finally:
        release.set()
    settled(model_vault)
    status = crm.status(model_vault)
    assert status["loading"] is False
    assert isinstance(status["bulk_load_seconds"], float) and status["bulk_load_seconds"] >= 0


# -- 1.13 the switch, the fallbacks and status ------------------------------- #


def test_off_starts_nothing_and_an_unknown_value_reads_as_off(model_vault, monkeypatch):
    for value in (crm.OFF, "fast"):
        monkeypatch.setenv(crm.ENV, value)
        assert crm.mode() == crm.OFF
        assert crm.pin(model_vault) is None
        crm.wake(model_vault)
    assert crm.status() == {"mode": crm.OFF, "core": "absent", "vaults": []}


def test_a_file_mode_vault_serves_todays_path_and_counts_file_mode(vault, monkeypatch, engine):  # noqa: F811
    monkeypatch.setenv(crm.ENV, engine)
    crm.reset()
    try:
        assert crm.pin(vault) is None
        assert crm.status(vault)["fallbacks"] == {crm.FILE_MODE: 1}
    finally:
        crm.reset()


@pytest.mark.parametrize("reason", [crm.ENGINE_ERROR, crm.VAULT_CAP, crm.EVICTED])
def test_each_fallback_serves_todays_answer_and_counts_its_reason(model_vault, monkeypatch, reason):
    with monkeypatch.context() as control:
        control.setenv(crm.ENV, crm.OFF)
        expected = answer(model_vault)
    model = settled(model_vault)
    assert crm.pin(model_vault) is model
    if reason == crm.ENGINE_ERROR:
        monkeypatch.setattr("evermatter.context_catalogue.read_journal_position", lambda root: 1 / 0)
    elif reason == crm.VAULT_CAP:
        monkeypatch.setenv(crm.MAX_BYTES_ENV, str(model.bytes - 1))
    else:
        # Another vault's publication passes the process cap, and this vault pinned least recently.
        monkeypatch.setenv(crm.PROCESS_MAX_BYTES_ENV, str(model.bytes))
        other = crm._vault(model_vault.parent / "other")
        crm._publish(other, replace(model, sequence=1))

    assert crm.pin(model_vault) is None
    assert answer(model_vault) == expected
    status = crm.status(model_vault)
    assert status["fallbacks"][reason] >= 1
    if reason == crm.EVICTED:
        assert status["evictions"] == 1
        assert status["evictions_by_reason"]["process_cap"] == 1
        # The next request reloads it in bulk, and the cap then evicts the other vault.
        settled(model_vault)
        assert crm.pin(model_vault) is not None


def test_native_without_the_core_serves_the_python_read_model_and_says_so(model_vault, monkeypatch):
    from evermatter import catalogue_native

    monkeypatch.setattr(catalogue_native, "companion", lambda: None)
    model = settled(model_vault)
    monkeypatch.setenv(crm.ENV, crm.NATIVE)
    assert crm.pin(model_vault) is model
    status = crm.status(model_vault)
    assert (status["core"], status["engine"], status[crm.MODULE_MISSING]) == ("absent", crm.PYTHON, 1)
    assert status["generation"] == model.sequence and status["pages"] == model.live_pages()


# -- 1.6 admission keys ---------------------------------------------------------- #


@pytest.fixture
def recall_vault(stored, monkeypatch, engine):  # noqa: F811
    """The stored vault with no writer bound, as a recall request meets it, and the read model settled."""
    _built(stored)
    monkeypatch.setenv(crm.ENV, engine)
    crm.reset()
    yield stored
    crm.reset()


@pytest.mark.parametrize("restricted", [False, True], ids=["owner", "cut-reader"])
def test_activate_search_and_ask_name_a_key_as_the_owner_and_as_a_cut_reader(recall_vault, monkeypatch, restricted):
    if restricted:
        restrict_external(recall_vault, 'tags: ["secret"]')
    settled(recall_vault)
    keys = []
    named = crm.admission_key
    monkeypatch.setattr(crm, "admission_key", lambda root, legs: keys.append(key := named(root, legs)) or key)

    # Activation carries as well as it lists task entries, so these three calls reach every lane's admission.
    with request_scope(EXTERNAL if restricted else owner_principal()), read.request_snapshot(recall_vault):
        commands.op_activate_context(recall_vault, turn="Which ferry does the lighthouse keeper log?")
        commands.op_search(recall_vault, query="tide")
        commands.op_ask_memory(recall_vault, query="lighthouse tide", mode="keyword", scope="kb-only", graph=False)

    assert keys and None not in keys
    assert crm.UNKEYED_LEG not in crm.status(recall_vault)["fallbacks"]
    # A cut reader's key names its cut by digest, and the owner's names none.
    assert any("cut" in repr(key) for key in keys) is restricted


def test_an_unkeyed_leg_serves_todays_answer_and_counts_its_reason(recall_vault, monkeypatch):
    # A blocked policy names no release identity, so no generation can key the caller's release leg.
    write_broken_policy(recall_vault)
    settled(recall_vault)

    def recall():
        answers = []
        with request_scope(EXTERNAL), read.request_snapshot(recall_vault):
            for call in (
                lambda: activation(recall_vault),
                lambda: answer(recall_vault),
            ):
                try:
                    answers.append(call())
                except Exception as error:  # noqa: BLE001 - a refusal is today's answer too
                    answers.append(type(error).__name__)
        return answers

    with monkeypatch.context() as control:
        control.setenv(crm.ENV, crm.OFF)
        expected = recall()
    assert recall() == expected
    assert crm.status(recall_vault)["fallbacks"][crm.UNKEYED_LEG] >= 1


# -- 1.7 verdicts --------------------------------------------------------------- #

#: The migrated Records collection whose held write refusal the store keeps at its own view path.
WORK_MANIFEST = "Knowledge Base/Records/Work/_collection.md"
MEMBER = f"{NOTES}/Member.md"
REF_TARGET = f"{NOTES}/Ref target.md"


@pytest.fixture
def store_served(stored, monkeypatch, engine):  # noqa: F811
    """The stored vault with the service's own store thread, which serves each store decision that does not run
    beside it, a policy that withholds `secret` pages from the external caller, and the read model settled."""
    restrict_external(stored, 'tags: ["secret"]')
    _built(stored)
    monkeypatch.setenv(crm.ENV, engine)
    crm.reset()
    if engine == crm.NATIVE:
        pytest.importorskip("evermatter_native")
    with store_thread(stored):
        assert crm.uses_native(settled(stored)) == (engine == crm.NATIVE)
        yield stored
    crm.reset()


def store_rows(root, sql, *args):
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as conn:
        return conn.execute(sql, args).fetchall()


def held_row(root):
    """The one held row that the migrated vault keeps: its ID, collection, view path and whole row."""
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        (row,) = conn.execute("SELECT * FROM held_candidates").fetchall()
    return row["held_id"], row["collection_id"], row["view_path"], dict(row)


def change_hold(root, restore=None):
    """Discard the held row, or `restore` it, as a hold changes: no `txns` row records it."""
    with closing(sqlite3.connect(connection.store_path(root), timeout=30)) as conn:
        if restore is None:
            conn.execute("DELETE FROM held_candidates")
        else:
            conn.execute(
                f"INSERT INTO held_candidates({','.join(restore)}) VALUES ({','.join('?' * len(restore))})",
                tuple(restore.values()),
            )
        conn.commit()


def txn_head(root):
    return store_rows(root, "SELECT COALESCE(MAX(txn_id), 0) FROM txns")[0][0]


@pytest.mark.parametrize("door", ["beside", "queued"])
def test_a_held_rows_release_reaches_one_witness_from_both_threads_and_its_verdict_stays_live(
    store_served, monkeypatch, door
):
    root = store_served
    held_id, cid, view, _row = held_row(root)
    if door == "queued":
        # A read that cannot stay beside the store runs on the store thread, as the read's own fallback queues it.
        monkeypatch.setattr(
            runtime.StoreServer, "read_beside",
            lambda self, work, **_keywords: self.call(work, wake_maintenance=False, read_only=True, initial=None),
        )
    opened, held_on = [], []
    open_witnesses, track_held = preview._opened_witnesses, connection.track_release_held

    def opening(vault_root, calls):
        found = open_witnesses(vault_root, calls)
        opened.append((threading.current_thread(), found))
        return found

    def tracking(conn, collection, held=None):
        # Only the record that lands in this page's witness: the store thread also reads holds for its own turns.
        registered = (connection._RELEASE_READERS.get() or {}).values()
        if any(witness is found.get(view) for _thread, found in opened for witness in registered):
            held_on.append(threading.current_thread())
        return track_held(conn, collection, held)

    monkeypatch.setattr(preview, "_opened_witnesses", opening)
    monkeypatch.setattr(connection, "track_release_held", tracking)
    # The held view is no catalogue page, so the request's generation names it here.
    model = settled(root)
    page_id = len(model.ids)
    model = replace(
        model, ids=model.ids.insert(view, page_id), verdicts={},
        pages=model.pages.updated({page_id: crm.PageRow(view, True, in_kb=True, in_vault=True)}),
    )

    def decide():
        with request_scope(owner_principal()), read.request_snapshot(root):
            legs = working_set._admission_legs(root, context_views.CallerView.current(root))
            with connection.recording_releases() as records:
                decider = crm._Decider(root, model, crm._revisions(root), records)
                verdict = decider.verdict(legs.page_visible, view)
                witnesses = records.since(view, 0)
            today = legs.page_visible(view)
        return verdict, witnesses, today

    (allowed, record), witnesses, today = decide()

    # The deciding thread opened the witness with the page's collection; the thread that served the read wrote the
    # held record into that same witness.
    (deciding_thread, opened_witnesses), = [(thread, found) for thread, found in opened if view in found]
    assert deciding_thread is threading.current_thread()
    assert witnesses == [opened_witnesses[view]]
    (witness,) = witnesses
    assert cid in witness.collections and witness.held_ids == {held_id: cid}
    serving = {thread.name for thread in held_on}
    assert serving == ({"exomem-collection-store"} if door == "queued" else {threading.current_thread().name})
    # A verdict that read a hold is never kept: the hold changes without a transaction that a generation names.
    assert allowed is True and allowed == today and record is None
    assert [table.verdict_class(page_id) for table in model.verdicts.values()] == [crm.LIVE]

    head = txn_head(root)
    change_hold(root)
    assert txn_head(root) == head
    # Nothing kept the first verdict, so the next request decides the page again and answers as the hold now does.
    (allowed, _record), _witnesses, today = decide()
    assert allowed is False and allowed == today


def entries_of(root, model, extra=()):
    """Publish the fixture's carriers as real journaled catalogue rows."""
    paths = sorted(path for path in model.ids if path.endswith(".md") and model.page_id(path) is not None)
    found = tuple(
        context_catalogue.TaskEntry(f"entry-{index}", "page", path, None, path.rsplit("/", 1)[-1][:-3], "active")
        for index, path in enumerate(paths)
    )
    catalogue = context_catalogue.ContextCatalogue(root)
    conn = catalogue._connect()
    with conn:
        conn.execute("DELETE FROM entries")
        for task in (*found, *extra):
            entry = context_catalogue.Entry(
                task.entry_id, task.kind, task.anchor_kind, task.path, task.ref, task.title,
                "", "", task.status, None, "", "", "", "",
            )
            context_catalogue._insert_entry(conn, entry, entry.digest())
    settled(root)
    return catalogue


#: A Planning anchor whose ref names another page, so its verdict reads that page too.
PLAN_ENTRY = context_catalogue.TaskEntry("plan-ref", "plan", f"{NOTES}/Alpha.md", REF_TARGET, "Alpha plan", "active")


def served_and_today(root, who, catalogue):
    """One request's task entries through the read model and through today's predicates, and each kept verdict
    of the request's key beside today's verdict of its leg on that page."""
    with request_scope(who), read.request_snapshot(root):
        caller = context_views.CallerView.current(root)
        legs = working_set._admission_legs(root, caller)
        today = working_set._todays_task_entries(catalogue, legs)
        served = working_set._task_entries(root, catalogue, caller, legs=legs)
        assert isinstance(served, crm.AdmittedSet)
        served = served.task_entries()
        model, revisions = crm.pin(root), crm._revisions(root)
        assert model is not None
        differences = []
        for leg in (legs.sees, legs.page_visible, legs.indexable):
            table = model.verdicts.get(("leg", crm.component(leg), revisions))
            for path, page_id in (model.ids.items() if table is not None else ()):
                state, _record = table.kept(page_id)
                if state != crm.UNDECIDED and (state == crm.ADMITTED) != bool(leg(path)):
                    differences.append((path, state))
        table = model.verdicts.get(("entries", crm.component(legs.sees), revisions))
        for entry in (catalogue.task_entries() if table is not None else ()):
            if (page_id := model.page_id(entry.path)) is None:
                continue
            kept, _record = table.kept_entry(page_id, entry)
            if kept is not None and kept != context_views._admits(entry, legs.sees):
                differences.append((entry.entry_id, kept))
    return served, today, differences


@pytest.mark.parametrize("who", [owner_principal(), EXTERNAL], ids=["owner", "cut-reader"])
def test_kept_verdicts_equal_todays_after_page_container_collection_held_and_ref_writes(store_served, who):
    import random

    root = store_served
    _held_id, _cid, _view, row = held_row(root)
    work = store_rows(root, "SELECT collection_id FROM collections WHERE manifest_path = ?", WORK_MANIFEST)[0][0]
    state = {"secret": False, "member": False, "ref": False, "held": True}
    tagged = "tags: [secret]\n"

    def note(title, front=""):
        return f"---\ntitle: {title}\ntype: note\n{front}---\n\n# {title}\n\nThe harbour master logs each ferry.\n".encode()

    def page_write():
        state["secret"] = not state["secret"]
        store_commit(root, puts=(write.PagePut(GAMMA, note("Gamma", tagged if state["secret"] else "")),))

    def container_write():
        # A container claim makes the member's verdict read its parents' content floors.
        state["member"] = not state["member"]
        claim = "container_member: unresolved\n" if state["member"] else ""
        store_commit(root, puts=(write.PagePut(MEMBER, note("Member", claim)),))

    def collection_write():
        rows = store_rows(root, "SELECT COUNT(*) FROM items WHERE collection_id = ?", work)[0][0]
        store_call(root, "record_memory", action="append", collection=work,
                   item={"title": f"Row {rows}", "count": rows}, why="seed")

    def held_write():
        state["held"] = not state["held"]
        change_hold(root, None if not state["held"] else row)

    def ref_write():
        state["ref"] = not state["ref"]
        store_commit(root, puts=(write.PagePut(REF_TARGET, note("Ref target", tagged if state["ref"] else "")),))

    writes = [page_write, container_write, collection_write, held_write, ref_write]
    rng = random.Random(20261219)
    store_commit(root, puts=(write.PagePut(REF_TARGET, note("Ref target")), write.PagePut(MEMBER, note("Member"))))
    for step in [*rng.sample(writes, len(writes)), *rng.choices(writes, k=3)]:
        step()
        catalogue = entries_of(root, settled(root), (PLAN_ENTRY,))
        for _request in range(2):  # the first request decides and keeps; the second reads what it kept
            answered, today, differences = served_and_today(root, who, catalogue)
            assert answered == today, step.__name__
            assert differences == [], step.__name__
    assert crm.status(root)["verdicts_decided"] > 0


def test_a_commit_to_one_collection_decides_again_only_that_collections_pages(store_served, monkeypatch):
    root = store_served
    work = store_rows(root, "SELECT collection_id FROM collections WHERE manifest_path = ?", WORK_MANIFEST)[0][0]
    others = {path for (path,) in store_rows(
        root, "SELECT manifest_path FROM collections WHERE collection_id != ? AND layout != 'file'", work)}
    decided = []
    decide = crm._decided

    def counting(vault_root, leg, path, row, records):
        decided.append(path)
        return decide(vault_root, leg, path, row, records)

    monkeypatch.setattr(crm, "_decided", counting)
    catalogue = entries_of(root, settled(root))
    for who in (owner_principal(), EXTERNAL):
        served_and_today(root, who, catalogue)
    model = settled(root)
    kept = {path for path in model.ids if model.page_id(path) is not None and any(
        table.verdict_class(model.page_id(path)) != crm.LIVE for table in model.verdicts.values())}
    assert WORK_MANIFEST in kept and others & kept

    store_call(root, "record_memory", action="append", collection=work, item={"title": "Next", "count": 1}, why="seed")
    after = settled(root)
    decided.clear()
    for who in (owner_principal(), EXTERNAL):
        answered, today, differences = served_and_today(root, who, catalogue)
        assert answered == today and differences == []

    again = set(decided)
    assert WORK_MANIFEST in again
    # A kept verdict of another collection's page, or of a page that the commit did not change, stays kept.
    assert again & kept <= {WORK_MANIFEST} | after.changed


@pytest.mark.parametrize("file_manifest", [False, True])
def test_the_skills_listing_reuses_only_current_verdicts_across_turns_and_saves(store_served, monkeypatch, file_manifest):
    from evermatter import capabilities, skills_context, working_set_index
    from evermatter.governance import egress

    root = store_served
    path = "Knowledge Base/Skills/harbour/SKILL.md"
    skill = b"---\nname: harbour\ndescription: Check ferry times.\n---\n# Harbour\n\nRead the schedule.\n"
    store_commit(root, puts=(write.PagePut(path, skill),))
    if not file_manifest:
        # The migration fixture built these anchors before its service could read the store.
        _built(root).close()
    else:
        context_catalogue.fold_paths(root, [path])
    settled(root)
    if not file_manifest:
        # The migration fixture also has a file-backed collection, outside both store journals.
        monkeypatch.setattr(skills_context, "_records_manifest_paths", lambda root: [WORK_MANIFEST])
    decided = []
    classify = egress._decide_units

    def observe(root, units, *args, **kwargs):
        decided.extend(units)
        return classify(root, units, *args, **kwargs)

    monkeypatch.setattr(egress, "_decide_units", observe)

    def serve(**kwargs):
        with request_scope(owner_principal()), read.request_snapshot(root):
            caller = context_views.CallerView.current(root)
            return skills_context.compile_block(root, caller, **kwargs)

    first = serve()
    assert any(item["name"] == "harbour" for item in first["items"]), first
    assert decided
    decided.clear()
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma")),))
    settled(root)
    assert serve(known_generation=first["generation"])["state"] == "unchanged"
    assert serve(known_generation=first["generation"], behind=True)["items"] == first["items"]
    assert serve() == first
    assert all(unit["provenance"]["path"] != path for unit in decided)
    if file_manifest:
        assert decided
    else:
        assert not decided and crm.status(root)["skills_listing"]["hits"] == 3
        assert any(item["name"] == "Work" for item in first["items"]), first
        surface = capabilities.ActiveSurfaceDescriptor("mcp", "product", True, ("read_memory",), tool_shape="public")
        with capabilities.active_surface(surface):
            call = capabilities.active_call_text("read_memory", {"path": "<ref>"})
            public = serve()
        assert public["items"] == first["items"] and public["generation"] == first["generation"]
        assert call in public["advice"] and call not in first["advice"]
        assert not decided and crm.status(root)["skills_listing"]["hits"] == 4
        work = store_rows(root, "SELECT collection_id FROM collections WHERE manifest_path = ?", WORK_MANIFEST)[0][0]
        store_call(root, "record_memory", action="append", collection=work,
                   item={"title": "New crossing", "count": 1}, why="seed")
        settled(root)
        assert serve() == first
        assert decided and crm.status(root)["skills_listing"]["collection_changed"] >= 1
    decided.clear()
    assert not any(item["name"] == "harbour" for item in serve(native={"harbour"})["items"])
    updated = skill.replace(b"ferry", b"crossing")
    store_commit(root, puts=(write.PagePut(path, updated),))
    context_catalogue.fold_paths(root, [path])
    settled(root)
    if not file_manifest:
        # Today's fold strips wikilinks. Supply a linked catalogue row to exercise the listing's release proof.
        entries = context_catalogue.ContextCatalogue.entries_by_id

        def linked_rows(catalogue, paths):
            return [
                replace(row, description="Check [[Gamma]] crossing times.") if row.path == path else row
                for row in entries(catalogue, paths)
            ]

        monkeypatch.setattr(context_catalogue.ContextCatalogue, "entries_by_id", linked_rows)
    with closing(working_set_index.WorkingSetIndex(root)) as index:
        index.rebuild()
    assert serve(known_generation=first["generation"])["generation"] != first["generation"]
    assert decided
    if not file_manifest:
        decided.clear()
        linked = serve()
        assert "[[Gamma]]" in linked["items"][0]["summary"]
        assert not decided
        store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma", "The winter schedule.")),))
        settled(root)
        assert serve() == linked
        assert decided
        assert crm.status(root)["skills_listing"]["page_changed"] >= 1


def test_the_skills_listing_rechecks_pending_conventions_and_release_inputs(store_served, monkeypatch):
    from evermatter import activation_conventions, layout, skills_context
    from evermatter.governance import policy
    from evermatter.vault_store import projector

    root = store_served
    skill_path = "Knowledge Base/Skills/beacon/SKILL.md"
    description = "Check the beacon before the first crossing and record its colour in the log."
    skill = f"---\nname: beacon\ndescription: {description}\ntags: [signal]\n---\n# Beacon\n".encode()
    store_commit(root, puts=(write.PagePut(skill_path, skill),))
    _built(root).close()
    settled(root)
    # The fixture's other manifest is file-backed and uses the independent live path above.
    monkeypatch.setattr(skills_context, "_records_manifest_paths", lambda _root: [WORK_MANIFEST])

    def serve(who=None, **kwargs):
        with request_scope(who or owner_principal()), read.request_snapshot(root):
            return skills_context.compile_block(root, context_views.CallerView.current(root), **kwargs)

    def count(reason):
        return crm.status(root)["skills_listing"].get(reason, 0)

    def summaries(block):
        return {item["name"]: item["summary"] for item in block["items"]}

    original = serve()
    assert summaries(original)["beacon"] == description
    assert serve() == original and count("hits") == 1
    cursor = context_catalogue.read_journal_position(root)

    # An area overlay can move a path selector even when its policy file and the listed pages stay put.
    inputs = count("inputs_changed")
    with monkeypatch.context() as membership_revision:
        membership_revision.setattr(layout, "selector_areas", lambda: layout.Areas(frozenset({"Research"})))
        assert serve() == original
        assert count("inputs_changed") == inputs + 1
    assert serve() == original

    with closing(context_catalogue.ContextCatalogue(root)) as catalogue:
        folded = catalogue.update(changed=[skill_path], limit=0, prove=False)
        assert folded["deferred"] == 1 and skill_path in catalogue.pending()
    assert context_catalogue.read_journal_position(root) == cursor
    inputs = count("inputs_changed")
    pending = serve(known_generation=original["generation"])
    assert pending["state"] == "behind" and "beacon" not in summaries(pending)
    assert count("inputs_changed") == inputs + 1
    context_catalogue.fold_paths(root, [skill_path])
    settled(root)
    assert serve() == original

    convention_revision = activation_conventions.load_conventions(root).content_hash
    limit = 40
    saved = store_call(
        root, "schema_memory", subject="activation-conventions", operation="save-conventions",
        proposal={"schema_version": 1, "budgets": {"skill_summary_max_chars": limit}},
        expected_hash=convention_revision, why="Fit skills into a shorter listing",
    )
    # This fixture has no service projector. Finish the save before testing a caller change at one revision.
    assert not projector.store_thread_runner(root)(lambda owner: projector.drain(root, owner))
    with read.request_snapshot(root, catch_up=True):
        assert activation_conventions.load_conventions(root).conventions.budget("skill_summary_max_chars") == limit, saved
    settled(root)
    shorter = serve(known_generation=original["generation"])
    assert shorter["state"] == "ready" and shorter["generation"] != original["generation"]
    summary = summaries(shorter)["beacon"]
    assert len(summary) <= limit and summary.endswith("…")

    # Same bytes and settings, a different release leg.
    inputs = count("inputs_changed")
    external = serve(EXTERNAL)
    assert summaries(external)["beacon"] == summary
    assert count("inputs_changed") == inputs + 1
    hits = count("hits")
    assert serve(EXTERNAL) == external and count("hits") == hits + 1

    # Same external caller, a scope edit that now withholds the skill.
    scope = policy.governance_root(root) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text().replace('tags: ["secret"]', 'tags: ["signal"]'), encoding="utf-8")
    inputs = count("inputs_changed")
    restricted = serve(EXTERNAL, known_generation=external["generation"])
    assert restricted["generation"] != external["generation"] and "beacon" not in summaries(restricted)
    assert count("inputs_changed") == inputs + 1
    assert summaries(serve())["beacon"] == summary


def test_a_warm_task_handle_only_revisits_live_paths(store_served, monkeypatch):
    root = store_served
    catalogue = entries_of(root, settled(root), (PLAN_ENTRY,))
    with request_scope(owner_principal()), read.request_snapshot(root):
        caller = context_views.CallerView.current(root)
        first = working_set._task_entries(root, catalogue, caller)
    assert isinstance(first, crm.AdmittedSet)
    assert first.entry(PLAN_ENTRY.path) == PLAN_ENTRY
    assert len(first) == len({entry.path for entry in first.task_entries()})

    stable = {
        first.model.pages.get(page_id).path for page_id in first.page_ids()
        if page_id not in first._table.selection.pending
    }
    assert stable
    checked = []
    stack = crm.Model.task_entries

    def entries(model, path):
        checked.append(path)
        return stack(model, path)

    monkeypatch.setattr(crm.Model, "task_entries", entries)
    with request_scope(owner_principal()), read.request_snapshot(root):
        caller = context_views.CallerView.current(root)
        second = working_set._task_entries(root, catalogue, caller)
    assert isinstance(second, crm.AdmittedSet)
    assert second.task_entries() == first.task_entries()
    assert not stable.intersection(checked)


@pytest.mark.parametrize("engine", [crm.PYTHON, crm.NATIVE])
def test_connections_follow_a_changed_target_in_both_directions_and_keep_the_reader_cut(
    store_served, engine,
):
    root = store_served
    alpha = f"{NOTES}/Alpha.md"
    hidden = f"{NOTES}/Hidden.md"
    private = page("Hidden", "See [[Gamma]].").replace(b"type: note", b'type: note\ntags: ["secret"]')
    store_commit(root, puts=(
        write.PagePut(DELTA, page("Delta")), write.PagePut(hidden, private),
        write.PagePut(GAMMA, page("Gamma", "See [[Delta]].")),
    ))

    def check(target):
        with closing(entries_of(root, settled(root))) as catalogue:
            model = settled(root)
            assert crm.uses_native(model) == (engine == crm.NATIVE)
            for who in (owner_principal(), EXTERNAL):
                with request_scope(who), read.request_snapshot(root):
                    caller = context_views.CallerView.current(root)
                    legs = working_set._admission_legs(root, caller)
                    today = {entry.path: entry for entry in working_set._todays_task_entries(catalogue, legs)}
                    actual = crm.AdmittedEntries(working_set._task_entries(root, catalogue, caller))

                    def links(entries, caller=caller):
                        unread = set()
                        rows = working_set.read_connections(
                            root, [GAMMA, target], by_path=entries, visible=caller.visible, per_seed=10,
                            defer_why=True, unread=unread, purpose=caller.purpose,
                        )
                        assert rows
                        return rows, unread

                    expected = links(today)
                    assert links(actual) == expected
                    assert links(actual) == expected
                    pairs = {(seed, item.target_path) for seed, (items, _) in expected[0].items() for item in items}
                    assert (GAMMA, target) in pairs and (target, GAMMA) in pairs
                    assert ((GAMMA, hidden) in pairs) == (who != EXTERNAL)
                    assert (GAMMA, alpha if target == DELTA else DELTA) not in pairs
                    if who != EXTERNAL:
                        # Give the shadow one extra target. Only the original reader may decide what the caller sees.
                        before = crm.status(root)["parity_differences"]
                        original = [row for path, row in today.items() if path != target]
                        both = crm.entries_by_path(crm.ParityEntries(original, actual.admitted))
                        assert links(both) == links(dict(both))
                        assert crm.status(root)["parity_differences"] == before + 1
                        assert crm._vault(root).differences[-1]["lane"] == "links"
            assert model.bytes_by_structure()["adjacency"] > 0

    check(DELTA)
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma", "See [[Alpha]].")),))
    check(alpha)


def test_a_warm_dense_mask_keeps_the_legacy_membership_after_a_save(store_served):
    import numpy as np

    from evermatter.embedding_index import EmbeddingIndex, _EmbCache

    root = store_served
    catalogue = entries_of(root, settled(root))
    index = EmbeddingIndex(root)

    def entries():
        with request_scope(owner_principal()), read.request_snapshot(root):
            caller = context_views.CallerView.current(root)
            admitted = working_set._task_entries(root, catalogue, caller)
            today = working_set._todays_task_entries(catalogue, working_set._admission_legs(root, caller))
            return admitted, {entry.path for entry in today}

    first, today = entries()
    assert isinstance(first, crm.AdmittedSet)
    selected = min(today)
    metadata = sorted([(selected, 0), (selected, 1), (DELTA, 0)])
    matrix = _EmbCache(0, 1, 0, 0.0, ("test", "test"), metadata, np.eye(len(metadata), dtype=np.float32))
    warm = index.task_admitted_mask(matrix, first)
    assert warm.tolist() == [path in today for path, _ in metadata]
    assert index.task_admitted_mask(matrix, first) is warm

    # Delta already has a matrix row but was absent from the model's ID space.
    store_commit(root, puts=(write.PagePut(f"{NOTES}/Cargo.md", page("Cargo")), write.PagePut(DELTA, page("Delta"))))
    catalogue = entries_of(root, settled(root))
    after, today = entries()
    assert isinstance(after, crm.AdmittedSet)
    assert DELTA in today and after.model.id_epoch is first.model.id_epoch
    assert index.task_admitted_mask(matrix, after).tolist() == [path in today for path, _ in metadata]
    # A slow request can pin before the save and reach the matrix after another reader mapped the new IDs.
    later = EmbeddingIndex(root)
    assert later.task_admitted_mask(matrix, after).tolist() == [path in today for path, _ in metadata]
    assert later.task_admitted_mask(matrix, first).tolist() == warm.tolist()


# -- 1.8 the published plan's storage ------------------------------------------------ #


@pytest.mark.parametrize("who", [owner_principal(), EXTERNAL], ids=["owner", "cut-reader"])
def test_search_ask_and_carry_at_a_held_generation_keep_no_plan_and_decide_no_kept_page(
    store_served, monkeypatch, who
):
    from evermatter import lexstore

    root = store_served
    store = lexstore.get_store(root)
    plans, decided = [], []
    plan, one, many = lexstore.LexicalStore._published_plan, crm._decided, crm._decided_many

    def planning(self, *args):
        plans.append(args[0])
        return plan(self, *args)

    def deciding_one(vault_root, leg, path, row, records):
        decided.append((crm.component(leg), path))
        return one(vault_root, leg, path, row, records)

    def deciding_many(vault_root, leg, rows, records):
        decided.extend((crm.component(leg), path) for path in rows)
        return many(vault_root, leg, rows, records)

    monkeypatch.setattr(lexstore.LexicalStore, "_published_plan", planning)
    monkeypatch.setattr(crm, "_decided", deciding_one)
    monkeypatch.setattr(crm, "_decided_many", deciding_many)
    # A served store binds a writer, so activation lists task entries only on the released-corpus path.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")

    def recall():
        with request_scope(who), read.request_snapshot(root):
            commands.op_search(root, query="tide")
            commands.op_ask_memory(root, query="lighthouse tide", mode="keyword", scope="kb-only", graph=False)
            # Activation carries as well as it lists task entries.
            commands.op_activate_context(root, turn="Which ferry does the lighthouse keeper log?")

    # The first request after the build syncs the context catalogue, so the generation moves once and that request
    # takes today's path, which keeps its own plan.
    recall()
    model = settled(root)
    decided.clear()
    plans.clear()
    recall()
    assert settled(root).sequence == model.sequence, "the generation holds across the requests"
    # Each page leg's kept verdicts, by the leg's key component. A live verdict (class 4) is decided per request.
    kept = {(key[1], path) for key, table in model.verdicts.items() if key[0] == "leg"
            for path, page_id in model.ids.items() if table.verdict_class(page_id) != crm.LIVE}
    assert kept
    decided.clear()
    from evermatter import catalogue_statistics

    rebuilt = []
    build = catalogue_statistics.Corpus.admitted

    def counted(self, paths, scope):
        rebuilt.append(scope)
        return build(self, paths, scope)

    monkeypatch.setattr(catalogue_statistics.Corpus, "admitted", counted)
    recall()
    assert not rebuilt
    assert settled(root).sequence == model.sequence
    # The next request decides only the pages whose verdict is live, and no plan or signature map exists.
    assert set(decided) & kept == set()
    assert plans == [] and not store._published_verdicts and not store._page_signature_maps

    # With the read model serving beside today's path, every admitted set equals today's.
    monkeypatch.setenv(crm.ENV, crm.PARITY)
    recall()
    assert crm.status(root)["parity_differences"] == 0


# -- 1.9 key invalidation ---------------------------------------- #


def decisions_by_component(monkeypatch):
    """Each `(key component, path)` that the read model decides with today's predicates, in order."""
    decided = []
    decide = crm._decided

    def counting(vault_root, leg, path, row, records):
        decided.append((crm.component(leg), path))
        return decide(vault_root, leg, path, row, records)

    monkeypatch.setattr(crm, "_decided", counting)
    return decided


def kept_paths(model, table_key):
    table = model.verdicts.get(table_key)
    return set() if table is None else {
        path for path, page_id in model.ids.items() if table.verdict_class(page_id) != crm.LIVE}


def test_a_policy_change_between_two_requests_decides_every_page_once_under_the_new_key(store_served, monkeypatch):
    from evermatter.governance import policy

    root = store_served
    catalogue = entries_of(root, settled(root))

    def visible_key():
        with request_scope(EXTERNAL), read.request_snapshot(root):
            legs = working_set._admission_legs(root, context_views.CallerView.current(root))
            return ("leg", crm.component(legs.page_visible), crm._revisions(root))

    served_and_today(root, EXTERNAL, catalogue)
    before, old_key = settled(root), visible_key()
    kept_before = kept_paths(before, old_key)
    assert kept_before

    # Another scope selector that names no page: the policy's fingerprint moves, and no verdict changes.
    scope = policy.governance_root(root) / "scopes" / "secret.yaml"
    scope.write_text(scope.read_text().replace('tags: ["secret"]', 'tags: ["secret", "unused-tag"]'))
    decided = decisions_by_component(monkeypatch)
    answered, today, differences = served_and_today(root, EXTERNAL, catalogue)
    assert answered == today and differences == []

    after, new_key = settled(root), visible_key()
    assert new_key != old_key
    kept_after = kept_paths(after, new_key)
    assert kept_after == kept_before
    # Every verdict that the new key keeps was decided once in that request, never read from the old key.
    counts = Counter(path for part, path in decided if part == new_key[1])
    assert {path: counts[path] for path in kept_after} == dict.fromkeys(kept_after, 1)


def test_a_manifest_only_revision_redecides_its_region_without_dropping_other_keys(store_served, monkeypatch):
    import yaml

    from evermatter.collection_store import authority
    from evermatter.vault import parse_frontmatter
    from evermatter.vault_store import projector

    root = store_served
    initial = settled(root)
    cid = next(cid for cid, row in initial.declarations.items() if row[1] == WORK_MANIFEST)
    # The migration fixture has no ready projection. A revision over a building projection replaces its table.
    projector.store_thread_runner(root)(lambda owner: owner.backfill_query_indexes(cid))
    assert store_rows(root, "SELECT state FROM query_projection_mappings WHERE collection_id = ?", cid) == [("ready",)]
    catalogue = entries_of(root, settled(root))
    who = owner_principal()
    served_and_today(root, who, catalogue)
    before = settled(root)
    kept = {path for path, page_id in before.ids.items() if any(
        key[0] == "leg" and table.verdict_class(page_id) != crm.LIVE for key, table in before.verdicts.items()
    )}
    assert WORK_MANIFEST in kept and {path for path in kept if path.startswith(NOTES)}

    front, body, _ = parse_frontmatter((root / WORK_MANIFEST).read_text(), strict=True)
    guards = store_call(root, "record_memory", action="inspect", collection=cid)["lifecycle_guards"]
    manifest = "---\n" + yaml.safe_dump({**front, "title": "Harbour Work"}, sort_keys=False) + "---\n" + body
    store_call(root, "record_memory", action="revise", collection=cid, why="revise the title",
               manifest_text=manifest, **guards)
    after = settled(root)
    assert after.declarations[cid] != before.declarations[cid]
    assert after.id_epoch is before.id_epoch, (before.generation, after.generation)

    decided = decisions_by_component(monkeypatch)
    answered, today, differences = served_and_today(root, who, catalogue)
    assert answered == today and differences == []
    repeated = {path for _part, path in decided}.intersection(kept)
    assert WORK_MANIFEST in repeated
    _, manifest_path, source, layout, _ = before.declarations[cid]
    region = {path for path in kept if authority._owns(
        {"manifest_path": manifest_path, "source_path": source, "layout": layout}, path,
    )}
    assert repeated <= region | after.changed


def test_a_source_move_selects_the_old_and_new_subtrees(store_served):
    root = store_served
    before = settled(root)
    cid = next(cid for cid, row in before.declarations.items() if row[1] == WORK_MANIFEST)
    old = (cid, WORK_MANIFEST, "Knowledge Base/Records/Work/Old", "markdown-items", "old")
    new = (cid, WORK_MANIFEST, "Knowledge Base/Records/Work/New", "markdown-items", "new")
    old_item = "Knowledge Base/Records/Work/OLD/first.md"
    new_item = "Knowledge Base/Records/Work/new/second.md"
    unrelated = "Knowledge Base/Records/Work/Newer/third.md"
    paths = (WORK_MANIFEST, old_item, new_item, unrelated)
    before = replace(
        before,
        pages=crm.Chunked.of(crm.PageRow(path, True) for path in paths),
        ownership_paths=crm._ownership_index(root, paths),
        declarations=before.declarations.insert(cid, old),
    )

    declarations, affected = crm._ownership_delta(root, before, frozenset((cid,)), {cid: new})

    assert declarations[cid] == new
    assert affected == {WORK_MANIFEST, old_item, new_item}


def test_live_keys_past_the_bound_drop_the_least_recently_read(store_served, monkeypatch):
    monkeypatch.setattr(crm, "KEYS_KEPT", 2)
    model = settled(store_served)
    first, second, third = (crm._table(model, ("leg", ("probe", index), ())) for index in range(3))
    assert first not in model.verdicts.values() and {second, third} <= set(model.verdicts.values())
    assert len(model.verdicts) == 2
    assert crm.status(store_served)["evictions_by_reason"]["key_count"] == 1


def test_search_withdraws_a_frame_when_only_its_parent_becomes_private(store_served, monkeypatch):
    from evermatter import find
    from evermatter.governance import egress

    root = store_served
    parent = "Knowledge Base/Evidence/video.mp4.md"
    frame = "Knowledge Base/Evidence/video.mp4.frames/frame.jpg.md"
    visible = b"---\ntype: source\nmedia_type: video\n---\n# Video\n"
    child = b"---\ntype: source\nparent_media: Knowledge Base/Evidence/video.mp4\nmedia_type: image\n---\n# Frame\n"

    def projection():
        with request_scope(EXTERNAL), read.request_snapshot(root):
            # A named-page cut can withhold the frame itself. Check the release predicate separately.
            for predicate in (find.caller_admission(root), egress.release_walk_filter(root, principal=EXTERNAL)):
                with monkeypatch.context() as control:
                    control.setenv(crm.ENV, crm.OFF)
                    expected = find.FreshnessSnapshot(root).admitted_paths("kb", predicate)
                actual = find.FreshnessSnapshot(root).admitted_paths("kb", predicate)
                assert isinstance(actual, crm.AdmittedSet)
                assert set(actual) == expected
            return actual

    store_commit(root, puts=(write.PagePut(parent, visible), write.PagePut(frame, child)))
    settled(root)
    original = projection()
    assert {parent, frame} <= original
    private = visible.replace(b"type: source", b"type: source\ntags: [secret]")
    store_commit(root, puts=(write.PagePut(parent, private),))
    settled(root)
    changed = projection()
    assert parent not in changed and frame not in changed
    assert frame in original


def test_a_key_that_exceeds_the_vault_cap_leaves_the_catalogue_and_its_pinned_reader_intact(store_served, monkeypatch):
    from evermatter import lexstore
    from evermatter.governance import egress

    root = store_served
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma")),))
    model = settled(root)
    base = crm.status(root)
    # Each engine names its own structures; the base generation must count its corpus either way.
    assert sum(model.corpus.bytes_by_structure().values()) > 0
    store = lexstore.get_store(root)
    with request_scope(owner_principal()), read.request_snapshot(root), store._query_connection() as conn:
        context = lexstore.RequestQueryContext(root, egress.release_walk_filter(root), None, caller_release=True)
        admitted = store._request_admitted_paths(conn, context)
        assert GAMMA in admitted
        expanded = crm.status(root)
        assert expanded["bytes"] > base["bytes"]
        monkeypatch.setenv(crm.MAX_BYTES_ENV, str(base["bytes"]))
        assert admitted.statistics("kb").pages > 0
        capped = crm.status(root)
        assert capped["key_evictions"] and capped["bytes"] == base["bytes"]
        assert capped["evictions_by_reason"]["key_bytes"] == capped["key_evictions"]
        assert GAMMA in admitted
    assert crm.pin(root) is model


@pytest.mark.parametrize("engine", [crm.PYTHON])  # Counts.changed records which Python documents were visited.
def test_a_page_edit_updates_only_its_terms_and_keeps_the_admitted_ranking(store_served, monkeypatch):
    from evermatter import bm25, catalogue_statistics, lexstore
    from evermatter.governance import egress

    root = store_served
    store = lexstore.get_store(root)
    tokens = bm25.tokenize("ferry harbour ferry lighthouse tide", query=True)

    def ranking():
        with request_scope(owner_principal()), read.request_snapshot(root), store._query_connection() as conn:
            visible = egress.release_walk_filter(root)
            context = lexstore.RequestQueryContext(root, visible, None, caller_release=True)
            admitted = store._request_admitted_paths(conn, context)
            assert isinstance(admitted, crm.AdmittedSet)
            assert GAMMA in admitted
            actual = store._bm25_query(conn, tokens, 20, "kb", admitted_paths=admitted)
            expected = store._bm25_query(conn, tokens, 20, "kb", admitted_paths=set(admitted))
            assert actual and [path for path, _ in actual] == [path for path, _ in expected]
            assert [score for _, score in actual] == pytest.approx(
                [score for _, score in expected], rel=1e-9, abs=1e-15,
            )
            return admitted, actual

    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma")),))
    settled(root)
    first, before = ranking()
    old = first.statistics("kb")
    counted = []
    change = catalogue_statistics.Counts.changed

    def observe(self, *, remove=(), add=()):
        remove, add = tuple(remove), tuple(add)
        counted.extend((*remove, *add))
        return change(self, remove=remove, add=add)

    monkeypatch.setattr(catalogue_statistics.Counts, "changed", observe)
    ranking()
    assert not counted
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma", "A lighthouse tracks the tide, tide, tide.")),))
    settled(root)
    second, after = ranking()
    assert before != after
    assert first.statistics("kb") == old
    assert first.model.corpus.documents[GAMMA] != second.model.corpus.documents[GAMMA]
    assert set(counted) == {handle.model.corpus.documents[GAMMA] for handle in (first, second)}


def test_native_ranking_keeps_an_old_reader_on_its_own_generation(store_served, monkeypatch):
    from evermatter import bm25, catalogue_native, lexstore
    from evermatter.governance import egress

    pytest.importorskip("evermatter_native")
    assert catalogue_native.companion() is not None
    root = store_served
    store = lexstore.get_store(root)
    monkeypatch.setenv(crm.ENV, crm.NATIVE)
    tokens = bm25.tokenize("ferry harbour ferry lighthouse tide", query=True)

    def ranking():
        model = settled(root)
        assert crm.uses_native(model)
        assert crm.status(root)["engine"] == crm.NATIVE
        assert crm.status(root)["bytes_by_structure"]["postings"] > 0
        with request_scope(owner_principal()), read.request_snapshot(root), store._query_connection() as conn:
            context = lexstore.RequestQueryContext(root, egress.release_walk_filter(root), None, caller_release=True)
            admitted = store._request_admitted_paths(conn, context)
            assert isinstance(admitted, crm.AdmittedSet)
            assert GAMMA in admitted
            generation = store._snapshot_generation(conn)
            rows = store._catalogue_rows(conn, generation)
            expected_rows = store._read_catalogue_state(conn, generation, rows.position, [])
            assert list(rows.pages.items()) == list(expected_rows.pages.items())
            assert dict(rows.revisions) == expected_rows.revisions
            assert not store._catalogue_row_states
            assert not store._admitted_statistics.get(lexstore._PAGE_STATISTICS)
            for allowed, filters in (
                (None, {}),
                ({GAMMA}, {"exclude_navigation": True, "exclude_raw_material": True}),
                (None, {"min_matched_terms": 2, "term_units": [[t, i, 1] for i, t in enumerate(tokens)]}),
            ):
                actual = store._bm25_query(conn, tokens, 20, "kb", allowed, admitted_paths=admitted, **filters)
                expected = store._bm25_query(conn, tokens, 20, "kb", allowed, admitted_paths=set(admitted), **filters)
                assert [path for path, _ in actual] == [path for path, _ in expected]
                assert [score for _, score in actual] == pytest.approx(
                    [score for _, score in expected], rel=1e-9, abs=1e-15,
                )
            # A caller with a complete release keeps SQLite's catalogue scores in both scopes.
            for scope in ("kb", "vault"):
                paths = {GAMMA, "Knowledge Base/Notes/Alpha.md", "Knowledge Base/Notes/Absent.md"}
                actual = store._bm25_query(conn, tokens, 20, scope, paths)
                with monkeypatch.context() as control:
                    control.setenv(crm.ENV, crm.OFF)
                    expected = store._bm25_query(conn, tokens, 20, scope, paths)
                assert actual and actual == expected
            assert crm.status(root)["fallbacks"].get(crm.ENGINE_ERROR, 0) == 0
            return admitted.statistics("kb").selection

    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma")),))
    first = ranking()
    before = first.rank(tokens, 20, 0.1)
    assert before
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma", "A lighthouse tracks the tide, tide, tide.")),))
    second = ranking()
    assert first.rank(tokens, 20, 0.1) == before
    assert second.rank(tokens, 20, 0.1) != before


def test_native_contacts_keep_the_live_filter_and_the_carry_limit(store_served, monkeypatch):
    from evermatter import bm25, lexstore, lifecycle_statuses
    from evermatter.governance import egress

    pytest.importorskip("evermatter_native")
    root = store_served
    store = lexstore.get_store(root)
    monkeypatch.setenv(crm.ENV, crm.NATIVE)
    store_commit(root, puts=tuple(
        write.PagePut(path, page(f"Harbour {number}", "The ferry follows the tide."))
        for number, path in enumerate((GAMMA, DELTA))
    ))
    model = settled(root)
    assert crm.uses_native(model)
    with request_scope(owner_principal()), read.request_snapshot(root):
        basis = lifecycle_statuses.Basis(root)
        visible = egress.release_walk_filter(root)

        def lookup():
            titles = store.title_contact_paths_result(
                bm25.token_units("harbour", query=True), "kb", None, {GAMMA, DELTA},
                visible=lambda p: p != GAMMA, status_basis=basis,
            )
            carry = store.carry_term_statistics(
                bm25.tokenize("ferry harbour tide", query=True), visible=visible, status_basis=basis,
                path_limit=lambda _n: 1, freshness=None, recall_checkpoint=None,
            )
            assert titles.readiness.complete and carry.readiness.complete
            assert titles.value == [DELTA]
            assert 2 in carry.value[0].values()
            return titles.value, carry.value

        actual = lookup()
        assert isinstance(actual[1][-1], crm.AdmittedSet)
        assert not crm.status(root)["fallbacks"].get(crm.ENGINE_ERROR)
        monkeypatch.setenv(crm.ENV, crm.OFF)
        assert actual == lookup()


def test_a_hidden_successor_neither_wins_the_native_rank_nor_blocks_a_partial_match(store_served, monkeypatch):
    from evermatter import find

    pytest.importorskip("evermatter_native")
    root = store_served
    question = "Which courier handles parcels abroad?"
    old = (
        f'---\ntitle: Gamma\ntype: note\nstatus: superseded\nsuperseded_by:\n  - "[[{DELTA[:-3]}]]"\n---\n'
        '# Gamma\n\nA courier takes our parcels overseas. Check the shipping tariff.\n'
    ).encode()
    new = f'---\ntitle: Delta\ntype: note\ntags: ["secret"]\n---\n# Delta\n\n{question}\n'.encode()
    store_commit(root, puts=(write.PagePut(GAMMA, old), write.PagePut(DELTA, new)))
    assert crm.uses_native(settled(root))

    def first(who, query):
        def hit():
            find.reset_result_cache()
            reply = commands.op_find(root, query=query, mode="keyword", limit=1)
            item = (reply["hits"] if isinstance(reply, dict) else reply)[0]
            return item["path"], item.get("match")

        with request_scope(who), read.request_snapshot(root):
            with monkeypatch.context() as control:
                control.setenv(crm.ENV, crm.OFF)
                expected = hit()
            actual = hit()
            assert actual == expected
            return actual

    assert first(owner_principal(), "shipping tariff") == (DELTA, {"kind": "successor", "of": GAMMA})
    assert first(EXTERNAL, "shipping tariff") == (GAMMA, None)
    assert first(owner_principal(), question)[0] == DELTA
    assert first(EXTERNAL, question) == (GAMMA, {"kind": "partial"})


def test_parity_keeps_the_original_answer_when_only_the_alternative_ranks_a_match(store_served, monkeypatch):
    from evermatter import bm25, lexstore
    from evermatter.governance import egress

    root = store_served
    store_commit(root, puts=(write.PagePut(GAMMA, page("Gamma", "The winter breakwater.")),))
    settled(root)
    store = lexstore.get_store(root)
    with request_scope(owner_principal()), read.request_snapshot(root), store._query_connection() as conn:
        context = lexstore.RequestQueryContext(root, egress.release_walk_filter(root), None, caller_release=True)
        candidate = store._request_admitted_paths(conn, context)
        assert isinstance(candidate, crm.AdmittedSet)
        tokens = bm25.tokenize("breakwater", query=True)
        assert store._bm25_query(conn, tokens, 3, "kb", admitted_paths=candidate)[0][0] == GAMMA
        monkeypatch.setenv(crm.ENV, crm.PARITY)
        # Reproduce a candidate that mistakenly includes one more page than the original search.
        original = crm.ParityPaths(set(candidate) - {GAMMA}, candidate)
        assert store._bm25_query(conn, tokens, 3, "kb", admitted_paths=original) == []
    assert crm.status(root)["parity_differences"] == 1
    assert crm._vault(root).differences == [
        {"lane": "admitted_rank", "pairs": [[candidate.model.page_id(GAMMA), None]]},
    ]
