"""Cold semantic saves and background publication in a temporary store."""

from __future__ import annotations

import threading
import time

import pytest
from conftest import initialize_vault_state_offline
from test_vault_store_rederive import READ_ONLY_NOTES, commit_policy, project

from evermatter import (
    edit,
    find,
    lexstore,
    relation_registry,
    semantic_contract,
    state_migration,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope
from evermatter.vault_store import (
    derivation,
    migrate,
    projector,
    read,
    rederive,
    sensitivity_lineage,
    write,
)

ALPHA = "Knowledge Base/Notes/Alpha.md"
BETA = "Knowledge Base/Notes/Beta.md"


@pytest.fixture
def store(tmp_path, monkeypatch, corpus_cache_on):
    root = tmp_path / "vault"
    (root / "Knowledge Base" / "Notes").mkdir(parents=True)
    (root / "Knowledge Base" / "_Schema").mkdir()
    initialize_vault_state_offline(root, source="relation fixture")
    monkeypatch.setattr(runtime, "_WORKER_WRITES", True)
    with library_scope(), connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            migrate.create_owner_schema(tx)
            tx.execute("INSERT INTO store_mode(id, mode, revision, changed_at, release) "
                       "VALUES (1, 'store', 1, 'now', 'test')")
            lexstore.stamp_catalogue_schema(tx)
            rederive.record_derived_from_files(tx, 1)
            sensitivity_lineage.prove_name_rule(tx)
            sensitivity_lineage.mark_ready(tx, sensitivity_lineage.claim_rules(root).digest())
        state_migration.record_vault_store_compatibility(root, authority_check=lambda: True, active=True)
        writer = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), writer, False))
        try:
            write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "notes",
                puts=(write.PagePut(ALPHA, b"# Alpha\n"), write.PagePut(BETA, b"# Beta\n")),
            ))
            project(writer, root)
            yield root, writer
        finally:
            preview._BOUND.reset(token)


def test_edit_after_a_missed_corpus_advance_reads_only_changed_pages(store, monkeypatch):
    root, writer = store
    previous = "Knowledge Base/Notes/Previous.md"
    assert semantic_contract.publish_store_corpus(root)
    semantic_contract.warm_writer_enrichment(root)
    monkeypatch.setattr(runtime, "on_store_thread", lambda path: path == root)
    warm_requests = []
    monkeypatch.setattr(runtime, "request_corpus_warm", warm_requests.append)
    advance = semantic_contract.advance_corpus_to_audit_point

    def decline_once(path, *, for_reader=False, named=()):
        assert path == root and not for_reader
        monkeypatch.setattr(semantic_contract, "advance_corpus_to_audit_point", advance)
        return False

    # Another writer's commit leaves durable intents, not a local cache notification.
    with monkeypatch.context() as other_writer:
        other_writer.setattr(derivation, "committed", lambda *args: None)
        write.commit(writer, write.StoreChange(
            write.Origin.GOVERNED, "Save another page",
            puts=(write.PagePut(previous, b"# Previous\n\nThe tide turned.\n"),),
        ))
    monkeypatch.setattr(semantic_contract, "advance_corpus_to_audit_point", decline_once)
    assert derivation.drain(root, writer, walk_names=False).batches == 1
    assert warm_requests == [root]
    assert not projector.drain(root, writer)
    assert (root / previous).is_file()
    assert not semantic_contract.corpus_is_resident(root)

    page, bodies, sources = read.StoreSnapshot.page, read.StoreSnapshot.bodies, read.StoreSnapshot.page_sources
    opened = set()

    def record_page(view, rel):
        result = page(view, rel)
        if result is not None:
            opened.add(rel)
        return result

    def record_bodies(view, rels):
        result = bodies(view, rels)
        opened.update(result)
        return result

    def record_sources(view):
        for source in sources(view):
            opened.add(source.meta.path)
            yield source

    monkeypatch.setattr(read.StoreSnapshot, "page", record_page)
    monkeypatch.setattr(read.StoreSnapshot, "bodies", record_bodies)
    monkeypatch.setattr(read.StoreSnapshot, "page_sources", record_sources)
    edit.edit(root, path=ALPHA, new_body="# Alpha\n\nAdded detail.", why="Add detail")
    assert b"Added detail." in writer.connection.execute(
        "SELECT body FROM store_pages WHERE path = ?", (ALPHA,),
    ).fetchone()[0]
    assert {rel for rel in opened if rel.endswith(".md")} == {ALPHA, previous}


@pytest.mark.parametrize("stale", [False, True])
def test_a_cold_edit_reads_no_pages_and_leaves_resolver_only_callers_alone(store, monkeypatch, stale):
    root, writer = store
    if stale:
        assert semantic_contract.publish_store_corpus(root)
        commit_policy(writer, root, READ_ONLY_NOTES)
        assert semantic_contract.borrow_published_corpus(root) is None
    monkeypatch.setattr(runtime, "on_store_thread", lambda path: path == root)
    requests = []
    monkeypatch.setattr(runtime, "request_corpus_warm", requests.append)
    reads = []

    def count(method):
        def counted(*args, **kwargs):
            reads.append(method.__name__)
            return method(*args, **kwargs)
        return counted

    for name in ("page", "bodies", "page_sources"):
        monkeypatch.setattr(read.StoreSnapshot, name, count(getattr(read.StoreSnapshot, name)))
    monkeypatch.setattr(edit, "load_editable", count(edit.load_editable))
    monkeypatch.setattr(find, "writer_resolver_snapshot", count(find.writer_resolver_snapshot))
    with pytest.raises(OpError) as refused:
        edit.edit(root, path=ALPHA, new_body="# Next", why="Add detail")
    assert refused.value.code == "MUTATION_WARMING"
    assert requests == [root]
    assert reads == []
    assert find.writer_resolver_snapshot(root, allow_disk=False) is None
    assert find.writer_resolver_snapshot(root) is not None
    assert requests == [root]


def test_background_publication_enriches_off_the_writer(store, monkeypatch):
    root, _ = store
    owner = threading.current_thread()
    monkeypatch.setattr(runtime, "on_store_thread", lambda path: threading.current_thread() is owner)
    calls = []
    enrich = semantic_contract.enrich_page_state

    def counted(path, state, *args, **kwargs):
        calls.append((state.path, runtime.on_store_thread(path)))
        return enrich(path, state, *args, **kwargs)

    monkeypatch.setattr(semantic_contract, "enrich_page_state", counted)
    entered, finish = threading.Event(), threading.Event()
    warm = semantic_contract.warm_writer_enrichment

    def held(path):
        entered.set()
        assert finish.wait(20)
        warm(path)

    monkeypatch.setattr(semantic_contract, "warm_writer_enrichment", held)
    monkeypatch.setattr(writer_lease, "_active_capture_preparation_retry", lambda: object())
    assert find.schedule_store_corpus_warm(root, stop=threading.Event())
    try:
        assert entered.wait(20)
        with pytest.raises(semantic_contract.CorpusBehind):
            semantic_contract.build_corpus_context_with_census(root, writer_preflight=True)
        assert not calls
    finally:
        finish.set()
        assert find.await_writer_enrichment(root, time.monotonic() + 30)
    assert (BETA, False) in calls
    assert semantic_contract.build_corpus_context_with_census(root, writer_preflight=True)[0].pages
    assert not any(on_writer for _, on_writer in calls)


def test_a_registry_save_warms_the_next_edit_without_rebuilding_the_corpus(store, monkeypatch):
    root, writer = store
    assert semantic_contract.publish_store_corpus(root)
    semantic_contract.warm_writer_enrichment(root)
    owner = threading.current_thread()
    calls = []
    enrich = semantic_contract.enrich_page_state
    builds = []

    def counted(path, state, *args, **kwargs):
        calls.append((state.path, threading.current_thread() is owner))
        return enrich(path, state, *args, **kwargs)

    def unexpected(*args, **kwargs):
        builds.append(True)
        pytest.fail("the registry save required a fresh structural corpus")

    monkeypatch.setattr(semantic_contract, "collect_store_corpus", unexpected)
    monkeypatch.setattr(semantic_contract, "_build_corpus_context_uncached", unexpected)
    monkeypatch.setattr(semantic_contract, "enrich_page_state", counted)
    monkeypatch.setattr(runtime, "request_writer_enrichment",
                        lambda path: find.schedule_writer_enrichment(path, stop=threading.Event()))
    relation_registry.save_registry(root, {
        "schema_version": 1,
        "extensions": {"journal.quotes": {"description": "Quotes the log.", "parent": "cites"}},
    })
    assert find.await_recall_resolver_warm()
    assert (BETA, False) in calls
    monkeypatch.setattr(runtime, "on_store_thread", lambda path: threading.current_thread() is owner)
    edit.edit(root, path=ALPHA, new_body="# Alpha\n\nAdded detail.", why="Add detail")
    assert b"Added detail." in writer.connection.execute(
        "SELECT body FROM store_pages WHERE path = ?", (ALPHA,),
    ).fetchone()[0]
    assert (BETA, True) not in calls
    assert not builds
