"""Store mode's read interface and the page-table half of its write commit.

OpenSpec make-vault-store-canonical tasks 1.2 and 1.6. The vault is the migration suite's generated
vault, moved into store mode by ``store-mode migrate``; the writer is a real store writer on the
migrated store, as the store thread holds it. The interpreter that dies in the atomicity case is a
real child process, killed by the operating system.
"""

from __future__ import annotations

import hashlib
import multiprocessing
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import copy_context
from pathlib import Path
from types import SimpleNamespace

import pytest
from hard_kill import KILLED, kill_self
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (  # noqa: F401
    ALPHA,
    BETA,
    DIAGRAM,
    migrate_apply,
    rollback_apply,
    vault,
)

from evermatter import (
    commands,
    epistemic_graph,
    media_store,
    reserved_paths,
    semantic_contract,
    state_migration,
    working_set,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import trusted_views
from evermatter.vault_store import ownership, read, write

LIMIT = 1 << 20
NEW = "Knowledge Base/Notes/Gamma.md"
EDITED = b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nAn edit that only the store holds.\n"


@pytest.fixture
def stored(vault):  # noqa: F811
    """The migration suite's vault, in store mode."""
    assert migrate_apply(vault) == 0
    return vault


@pytest.fixture
def writer(stored):
    """The store's writer, as the store thread holds it."""
    path = connection.store_path(stored)
    with connection.open_writer(path, lease_check=lambda: True) as handle:
        yield CollectionWriter(stored, handle)


def put(rel, body, **keywords):
    return write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(rel, body),), **keywords
    )


def rows(root, sql, *arguments):
    """Rows of the store's tables, read whole: an unguarded reader, which the store guard would deny these tables."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def stored_body(root, rel):
    return rows(root, "SELECT body FROM store_pages WHERE path = ?", rel)[0][0]


def test_stranded_receipt_waits_for_current_store_rows_then_retires_despite_stale_sidecars(
    stored, writer, monkeypatch
):
    import test_pending_recall_delta as delta

    from evermatter import derived_receipts, index_sync, pending_recall
    from evermatter.vault_store import derivation

    # A proven deletion leaves no stored body. An outside editor can then recreate the file.
    original = "# Gamma\n\nOriginal text.\n"
    (stored / NEW).write_text(original)
    delta._publish_change(
        stored,
        batch_id="prior-save",
        generation="prior",
        changes=((NEW, original, None, None),),
    )
    edited = b"# Gamma\n\nChanged outside the store.\n"
    (stored / NEW).write_bytes(edited)
    receipt = derived_receipts._load_receipt(stored, "prior-save")
    proof = derived_receipts.prove_committed(stored, receipt, current_generation="current")
    assert proof.outcome == "reconcile_required"

    expected = {NEW: hashlib.sha256(edited).hexdigest()}
    with read.request_snapshot(stored):
        assert not pending_recall.recall_lanes_hold(stored, expected)
        write.commit(writer, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "refresh", refresh=(NEW,)))
        derivation.drain(stored, writer)
        assert pending_recall.recall_lanes_hold(stored, expected)

    report = derived_receipts.reconcile_stranded_batches(
        stored, converge=index_sync.converge_paths_from_current_bytes
    )
    assert report == {"stranded": 1, "retired": 1, "remaining": 0}
    assert not derived_receipts.snapshot_pending_visibility(stored, limit=1).paths

    # A subsequent save can leave both the file and the two indexes behind the stored body.
    with monkeypatch.context() as patch:
        patch.setattr(derivation, "SLICE_SECONDS", 0)
        write.commit(writer, put(NEW, edited + b"Saved in the store.\n"))
    assert not pending_recall.recall_lanes_hold(stored, expected)


@pytest.mark.parametrize("store_rows", ["old_schema", "pending_derivation"])
def test_replaying_a_full_index_receipt_keeps_store_recall_admitted(stored, writer, monkeypatch, store_rows):
    from evermatter import deferred_index, freshness, index_sync, lexstore, readiness
    from evermatter.vault_store import derivation

    if store_rows == "old_schema":
        with writer.handle.transaction() as tx:
            tx.execute(
                "UPDATE meta SET value = ? WHERE key = 'schema_version'",
                (str(lexstore.SCHEMA_VERSION - 1),),
            )
    else:
        original = stored_body(stored, ALPHA)
        edited = original.replace(b"lighthouse keeper", b"lighthouse warden")
        assert edited != original
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "SLICE_SECONDS", 0)
            write.commit(writer, put(ALPHA, edited))
        assert rows(stored, "SELECT path FROM store_derivation_queue WHERE path = ?", ALPHA) == [(ALPHA,)]

    file_catalogue = lexstore.lexical_path(stored)
    with closing(sqlite3.connect(file_catalogue)) as old, old:
        old.execute(
            "UPDATE meta SET value = ? WHERE key = 'schema_version'",
            (str(lexstore.SCHEMA_VERSION - 1),),
        )
    assert lexstore.store_rows_serve(stored)
    assert deferred_index.add_full(stored, [ALPHA]) == 1

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    freshness.reset_custody_telemetry()
    readiness.reset()
    try:
        readiness.mark_ready("retrieval_catalog")
        index_sync.drain_deferred_work(stored)
        assert readiness.is_ready("retrieval_catalog")
    finally:
        readiness.reset()

    assert lexstore.repair_progress(stored) is None
    assert deferred_index.snapshot_full(stored, paths={ALPHA}) == []
    assert not any(report.mismatches for report in freshness.custody_reports_for(ALPHA))
    assert lexstore.search_bm25(stored, "lighthouse", 3, scope="kb")


@pytest.mark.parametrize("backend", ["auto", "python"])
def test_replaying_a_suppressed_record_keeps_the_file_catalogue_idle(stored, monkeypatch, backend):
    from test_records_recall_index_sync import _records_manifest

    from evermatter import deferred_index, index_sync, lexstore, readiness, recall_policy, warmup

    raw = stored / "Knowledge Base" / "Records" / "Example" / "items" / "entry.md"
    raw.parent.mkdir(parents=True)
    (raw.parent.parent / "_collection.md").write_text(_records_manifest(), encoding="utf-8")
    raw.write_text("Structured input\n", encoding="utf-8")
    rel = raw.relative_to(stored).as_posix()
    suppressed = recall_policy.partition_markdown_paths(stored, [raw]).suppressed_paths
    assert [item.rel_path for item in suppressed] == [rel]
    file_catalogue = lexstore.lexical_path(stored)
    with closing(sqlite3.connect(file_catalogue)) as old, old:
        old.execute(
            "INSERT INTO pages(path, mtime_ns, updated, in_kb, in_vault, is_nav) "
            "VALUES (?, 1, '2026-01-01', 1, 1, 0)",
            (rel,),
        )
        old.execute("DROP TABLE semantic_units")
    assert deferred_index.add_full(stored, [rel]) == 1

    monkeypatch.setenv("EVERMATTER_VAULT_PATH", str(stored))
    monkeypatch.setenv("EVERMATTER_LEXICAL_BACKEND", backend)
    readiness.reset()
    try:
        readiness.manage_runtime()
        readiness.begin_warm()
        assert warmup.warm_retrieval_catalog(stored)
        index_sync.drain_deferred_work(stored)
        assert readiness.is_ready("retrieval_catalog")
        assert lexstore.repair_progress(stored) is None
        assert not deferred_index.snapshot_full(stored, paths={rel})

        # An explicit cleanup must report that the same file catalogue could not be purged.
        assert not index_sync.purge_semantic_only(stored, [rel])
        assert lexstore.repair_progress(stored) is None
        with closing(sqlite3.connect(file_catalogue)) as old:
            assert old.execute("SELECT 1 FROM pages WHERE path = ?", (rel,)).fetchone() == (1,)
    finally:
        lexstore.await_repairs_idle(stored, timeout=5)
        readiness.reset()


def test_lexical_write_reports_incomplete_when_it_cannot_read_the_store_mode(
    vault, monkeypatch,  # noqa: F811
):
    from evermatter import find_corpus, lexstore

    def unavailable(_vault):
        raise OSError("temporary mode read failure")

    monkeypatch.setattr(find_corpus, "store_serves", unavailable)

    assert lexstore.upsert_after_write(vault, [vault / ALPHA]) is False


def test_store_drain_derives_a_labelled_mention_from_canonical_entity_metadata(stored, writer):
    untyped = "Knowledge Base/Entities/Libraries/Unclassified.md"
    write.commit(writer, put(untyped, b"# Unclassified\n\nA page without frontmatter.\n"))
    assert rows(stored, "SELECT frontmatter_json FROM store_pages WHERE path = ?", untyped) == [(None,)]
    entity = "Knowledge Base/Entities/Libraries/Flint Registry.md"
    write.commit(writer, put(entity, (
        b"---\ntitle: Flint Registry\ntype: entity\nentity_type: library\nstatus: active\n"
        b"aliases: [Flint Catalogue]\n---\n"
    )))
    note = "Knowledge Base/Notes/Registry use.md"
    source = b"---\ntitle: Registry use\ntype: insight\n---\n\nFlint Catalogue logged the change.\n"
    write.commit(writer, put(note, source))

    assert rows(stored, "SELECT relation_type, dst_key FROM graph_edges WHERE source_path = ? AND origin = ?",
                note, "name_mention") == [("mentions", f"file:{entity}")]
    assert stored_body(stored, note) == source
    mentions = commands.op_list_inbound_links(stored, target=entity)["derived_mentions"]
    assert [(row["path"], row["origin"]) for row in mentions["mentions"]] == [(note, "name_mention")]


def test_a_corpus_build_asks_for_the_vaults_mode_as_often_for_many_pages_as_for_few(stored, writer, monkeypatch):
    """Defect: the build looked at the mode's file on disk for each page, so a start grew with the vault."""
    from evermatter.vault_store import mode

    looks, real = [], mode._manifest_signature
    monkeypatch.setattr(mode, "_manifest_signature", lambda manifest: looks.append(manifest) or real(manifest))
    asked = []
    for number in range(2):
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=tuple(
            write.PagePut(f"Knowledge Base/Notes/Tide {number}-{page}.md", b"---\ntype: insight\n---\n\n- [risk] A tide.\n")
            for page in range(1 + 30 * number)
        )))
        semantic_contract.reset_corpus_context_cache()
        looks.clear()
        semantic_contract.warm_corpus_context(stored)
        asked.append(len(looks))
    assert asked[1] <= asked[0] + 5


def test_store_drain_relinks_earlier_prose_as_entity_names_change(stored, writer, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    original = "Knowledge Base/Entities/Libraries/Amber Registry.md"
    other = "Knowledge Base/Entities/Libraries/Quartz Archive.md"
    notes = (
        ("Knowledge Base/Notes/Amber use.md", b"Amber Registry replied."),
        ("Knowledge Base/Notes/Service use.md", "™ Services replied.".encode()),
    )
    raw_notes = [(rel, b"---\ntype: insight\n---\n\n" + sentence + b"\n") for rel, sentence in notes]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(
            write.PagePut(rel, raw) for rel, raw in raw_notes
        ),
    ))
    semantic_contract.warm_corpus_context(stored)
    published = semantic_contract.borrow_published_corpus(stored)
    assert published is not None and published.store_revision is not None
    files = tmp_path / "file-mode"
    for rel, raw in raw_notes:
        target = files / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)

    def entity(title, aliases, status="active"):
        return (f"---\ntitle: {title}\ntype: entity\nentity_type: library\n"
                f"status: {status}\naliases: [{aliases}]\n---\n").encode()

    def mentions():
        return rows(stored, "SELECT source_path, dst_page_key FROM graph_edges WHERE origin = ? "
                            "ORDER BY source_path", "name_mention")

    def put_and_compare(path, raw, expected):
        write.commit(writer, put(path, raw))
        resident = semantic_contract.borrow_published_corpus(stored)
        assert resident is not None
        assert resident.store_revision == rows(stored, "SELECT revision FROM store_mode WHERE id = 1")[0][0]
        target = files / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        graph = epistemic_graph.EpistemicGraphIndex(files)
        graph.rebuild_all()
        file_mentions = sorted(
            (edge["source_path"], edge["dst_key"]) for edge in graph.edges()
            if edge["origin"] == "name_mention"
        )
        assert mentions() == file_mentions == expected

    assert mentions() == []
    put_and_compare(original, entity("Amber Registry", "TM Services"), [(rel, f"file:{original}") for rel, _ in notes])
    put_and_compare(other, entity("Quartz Archive", "TM Services"), [(notes[0][0], f"file:{original}")])
    put_and_compare(original, entity("Brass Registry", ""), [(notes[1][0], f"file:{other}")])
    put_and_compare(other, entity("Quartz Archive", "TM Services", status="retired"), [])


def test_a_store_an_older_build_set_up_serves_an_entitys_mentions_before_its_owner_pass(stored, writer):
    """A store that an older build set up has no name-mention index until its owner pass creates it.
    A connections read that named that index failed on every such store."""
    entity = "Knowledge Base/Entities/Libraries/Flint Registry.md"
    note = "Knowledge Base/Notes/Registry use.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(
        write.PagePut(entity, b"---\ntitle: Flint Registry\ntype: entity\nentity_type: library\nstatus: active\n---\n"),
        write.PagePut(note, b"---\ntitle: Registry use\ntype: insight\n---\n\nFlint Registry logged the change.\n"),
    )))
    with writer.handle.transaction() as tx:
        tx.execute("DROP INDEX idx_graph_name_mentions")
    by_path = {path: SimpleNamespace(status="active", ref=path, title=path) for path in (entity, note)}

    served = working_set.read_connections(stored, [entity], by_path=by_path, visible=None, per_seed=1)

    assert {seed: [(item.target_path, item.origin) for item in listed] for seed, (listed, _omitted) in served.items()} == {
        entity: [(note, "name_mention")],
    }


@pytest.mark.parametrize("related, linked", [
    ("[[Flint Registry]]", "[[Flint Registry.md]]"),
    ("[[Knowledge Base/Notes/target]]", "[[Knowledge Base/Notes/target.md]]"),
])
def test_store_drain_derives_a_page_whose_body_link_repeats_a_frontmatter_target(stored, writer, related, linked):
    pages = [
        (f"Knowledge Base/Entities/Libraries/{title}.md",
         f"---\ntitle: {title}\ntype: entity\nentity_type: library\nstatus: active\n---\n".encode())
        for title in ("Flint Registry", "Nacre Station")
    ]
    pages.append(("Knowledge Base/Notes/target.md", b"---\ntype: insight\n---\n\nA target note.\n"))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=tuple(write.PagePut(rel, raw) for rel, raw in pages),
    ))
    note = "Knowledge Base/Notes/Repeated link.md"
    write.commit(writer, put(note, (
        f"---\ntype: insight\nrelated: ['{related}']\n---\n\nSee {linked}. Nacre Station opened.\n"
    ).encode()))

    assert rows(stored, "SELECT path, failed_code FROM store_derivation_queue") == []
    assert rows(stored, "SELECT dst_key FROM graph_edges WHERE source_path = ? AND origin = ?",
                note, "name_mention") == [("file:Knowledge Base/Entities/Libraries/Nacre Station.md",)]


@pytest.mark.parametrize("committed", [False, True])
def test_inherited_worker_snapshot_cannot_mix_revisions(stored, writer, committed):
    """A worker may join only the request's revision; a raced worker tells the caller to retry."""
    with read.request_snapshot(stored):
        def body():
            with read.snapshot(stored) as view:
                return view.revision, view.page(ALPHA).body

        pinned = body()
        if committed:
            write.commit(writer, put(ALPHA, EDITED))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(copy_context().run, body)
            if committed:
                with pytest.raises(connection.CollectionStoreError) as refused:
                    future.result()
                assert refused.value.code == "VAULT_STORE_SNAPSHOT_CHANGED"
                assert "retry the request" in str(refused.value)
                assert body() == pinned  # The original request still holds its pinned bytes and revision.
            else:
                assert future.result() == pinned
    if committed:
        # The commit's revision, and one more for the derivation of its rows.
        assert body() == (pinned[0] + 2, EDITED)


def test_fresh_mutation_read_preserves_the_pinned_request_and_inherited_worker(stored, writer):
    """A guarded recheck needs current commits without changing the request's earlier read view."""
    with read.request_snapshot(stored):
        with read.snapshot(stored) as pinned:
            earlier = pinned.revision, pinned.page(ALPHA).body
        write.commit(writer, put(ALPHA, EDITED))

        def current():
            with read.snapshot(stored, join_request=False) as view:
                return view.revision, view.page(ALPHA).body

        # The commit's revision, and one more for the derivation of its rows.
        latest = earlier[0] + 2
        with ThreadPoolExecutor(max_workers=1) as pool:
            assert pool.submit(copy_context().run, current).result(timeout=10) == (latest, EDITED)
        assert current() == (latest, EDITED)
        with read.snapshot(stored) as unchanged:
            assert (unchanged.revision, unchanged.page(ALPHA).body) == earlier


def test_path_resolution_uses_stored_files_and_folders_without_probing_projections(
    stored, writer, monkeypatch
):
    """A missing or symlinked projection must not change existence, kind or containment refusals."""
    folder = "Knowledge Base/_Schema/virtual"
    write.commit(writer, put(f"{folder}/settings.md", b"# Settings\n"))
    (stored / ALPHA).unlink()
    (stored / ALPHA).symlink_to(stored.parent / "outside.md")
    alias = "Knowledge Base/note-alias"
    (stored / alias).symlink_to(stored / "Knowledge Base/Notes", target_is_directory=True)
    real_stat = os.stat
    real_lstat = os.lstat

    def watching(real):
        def watched(path, *args, **kwargs):
            assert str(path) != str(stored / ALPHA), "stored leaf reached the filesystem"
            return real(path, *args, **kwargs)
        return watched

    monkeypatch.setattr(os, "stat", watching(real_stat))
    monkeypatch.setattr(os, "lstat", watching(real_lstat))
    with read.request_snapshot(stored):
        assert vault_module.resolve_under_vault(stored, ".", must_be_dir=True)[0] == stored
        resolution = vault_module.resolve_under_vault(
            stored, ALPHA, must_exist=True, must_be_file=True, return_details=True,
        )
        assert resolution.resolved_relative == ALPHA
        assert vault_module.resolve_under_vault(stored, f"{alias}/Alpha.md")[1] == ALPHA
        assert vault_module.resolve_under_vault(
            stored, "Knowledge Base/Notes/../Notes/Alpha.md", must_exist=True,
        )[1] == ALPHA
        assert vault_module.resolve_under_vault(
            stored, folder, must_exist=True, must_be_dir=True,
        )[1] == folder
        with pytest.raises(vault_module.VaultPathError) as wrong_kind:
            vault_module.resolve_under_vault(stored, ALPHA, must_be_dir=True)
        assert wrong_kind.value.code == "NOT_A_DIR"
        with pytest.raises(vault_module.VaultPathError) as wrong_kind:
            vault_module.resolve_under_vault(stored, folder, must_be_file=True)
        assert wrong_kind.value.code == "NOT_A_FILE"
        with pytest.raises(vault_module.VaultPathError) as absent:
            vault_module.resolve_under_vault(stored, NEW, must_exist=True)
        assert absent.value.code == "NOT_FOUND"
        with pytest.raises(vault_module.VaultPathError) as escape:
            vault_module.resolve_under_vault(stored, "../outside.md", must_exist=True)
        assert escape.value.code == "INVALID_PATH"


@pytest.mark.parametrize("projection", ["missing", "stale"])
def test_creation_guards_an_unguarded_stored_auxiliary(stored, writer, projection):
    """Creation must bind canonical auxiliary bytes with either a missing or stale projection."""
    from test_relation_review import _ID_B, _PAGE_B, _source

    from evermatter import relation_review
    from evermatter.collection_store import preview

    auxiliary = "Knowledge Base/nav.md"
    write.commit(writer, put(auxiliary, b"# Earlier navigation\n"))
    source = _source(_ID_B)
    with preview.preview_store(stored, writer.handle):
        validation = relation_review.validate_creation_draft(
            stored, path=_PAGE_B, source=source, draft_id=_ID_B, operation="create",
        )
        if projection == "stale":
            (stored / auxiliary).write_bytes(b"# Projection decoy\n")
        else:
            (stored / auxiliary).unlink(missing_ok=True)
        relation_review.commit_creation_draft(
            stored, path=_PAGE_B, source=source, draft_id=_ID_B, operation="create",
            relation_disposition="reviewed_none", relation_review_hash=validation.draft_hash,
            relation_review_reason="No matching relation in this draft",
            auxiliary_writes=(vault_module.PlannedWrite(stored / auxiliary, "# Current navigation\n"),),
        )
    assert stored_body(stored, auxiliary) == b"# Current navigation\n"
    assert stored_body(stored, _PAGE_B) == source.encode("utf-8")


def test_a_history_that_could_not_be_read_in_time_is_busy_and_not_a_taken_identity(stored, writer, monkeypatch):
    """Defect (25 Dec 2026): the check of a draft's identity ran out of time, and the save ended as taken."""
    from test_relation_review import _ID_B, _PAGE_B, _source

    from evermatter import relation_review
    from evermatter.cli_ops import OpError
    from evermatter.collection_store import preview

    source = _source(_ID_B)
    with preview.preview_store(stored, writer.handle):
        validation = relation_review.validate_creation_draft(
            stored, path=_PAGE_B, source=source, draft_id=_ID_B, operation="create",
        )

        def commit():
            relation_review.commit_creation_draft(
                stored, path=_PAGE_B, source=source, draft_id=_ID_B, operation="create",
                relation_disposition="reviewed_none", relation_review_hash=validation.draft_hash,
                relation_review_reason="No matching relation in this draft",
            )

        with monkeypatch.context() as patched:
            patched.setattr(relation_review, "_LIFECYCLE_CENSUS_SECONDS", 0)
            with pytest.raises(OpError) as busy:
                commit()
        assert (busy.value.code, busy.value.details["committed"]) == ("MUTATION_BUSY", False)
        assert not rows(stored, "SELECT 1 FROM store_pages WHERE path = ?", _PAGE_B)
        commit()
    assert stored_body(stored, _PAGE_B) == source.encode("utf-8")


def test_a_file_mode_vault_refuses_a_snapshot_instead_of_reading_empty(vault):  # noqa: F811
    """A reader that takes a vault whose mode it cannot confirm for an empty store."""
    with pytest.raises(connection.CollectionStoreError, match=read.NOT_ACTIVE):
        read.current_revision(vault)


def test_after_a_migration_each_owned_page_reads_from_the_store_as_it_reads_from_the_disk(stored):
    """A read interface that drifts from what the migration stored: different bytes, or a different
    hash, size, modification time or revision than the projection manifest records."""
    served = 0
    with read.snapshot(stored) as view:
        manifest = {
            path: tuple(rest)
            for path, *rest in view.connection.execute(
                "SELECT path, sha256, size, mtime_ns, revision FROM store_manifest"
            )
        }
        for owned in ownership.iter_owned(stored):
            if owned.ownership is not ownership.Ownership.PAGE:
                continue
            assert read.owned_bytes(stored, owned.rel) == (stored / owned.rel).read_bytes()
            meta = view.page_meta(owned.rel)
            assert (meta.sha256, meta.size, meta.mtime_ns, meta.revision) == manifest[owned.rel]
            served += 1
    assert served >= 2, "the vault must hold pages for this check to mean anything"


def test_the_resolver_of_a_store_mode_vault_holds_what_a_disk_walk_of_the_same_pages_gives(stored):
    """A resolver that adds or drops a page that the disk walk reaches, so a link resolves to
    another page, or to none, in store mode."""
    walked = vault_module.WikilinkResolver.from_entries(
        stored,
        (
            (
                path.relative_to(stored).as_posix(),
                vault_module.title_key_from_bytes(path.read_bytes(), path),
            )
            for path in vault_module.walk_vault_md(stored)
        ),
    )
    resolver = vault_module.WikilinkResolver(stored)
    assert (resolver.full_paths, resolver.stems, resolver.titles) == (
        walked.full_paths,
        walked.stems,
        walked.titles,
    )
    assert len(resolver.full_paths) >= 2, "the vault must hold pages for this to mean anything"


def test_a_page_committed_but_not_yet_projected_is_listed_among_its_folders_children(
    stored, writer
):
    """A collision check that reads the projection lets a new page take the name of a page that
    the store holds and the projector has not written."""
    write.commit(writer, put(NEW, EDITED))
    assert not (stored / NEW).exists()
    with read.snapshot(stored) as view:
        listed = {child.name: child.is_dir for child in view.children("Knowledge Base/Notes")}
    assert listed["Gamma.md"] is False


def test_a_folders_children_are_its_direct_pages_and_folders_each_listed_once(stored, writer, monkeypatch):
    """A listing that shows a deep page as a child, repeats a folder once per page below it, or
    skips the sibling that sorts right after the folder."""
    monkeypatch.setattr(read, "KEYS_PER_QUERY", 2)
    pages = ("Deep/One.md", "Deep/Two.md", "Deep/Three.md", "Deep0.md", "Deep.md")
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "test",
            puts=tuple(write.PagePut(f"Knowledge Base/Notes/{page}", EDITED) for page in pages),
        ),
    )
    with read.snapshot(stored) as view:
        listed = [(child.name, child.is_dir) for child in view.children("Knowledge Base/Notes")]
    assert [item for item in listed if item[0].startswith("Deep")] == [
        ("Deep.md", False),
        ("Deep", True),
        ("Deep0.md", False),
    ]


def test_a_folder_existence_check_does_not_read_its_descendants(tmp_path, monkeypatch):
    """Checking whether a folder exists must stop at its first stored path."""
    root = tmp_path / "vault"
    monkeypatch.setattr(read.mode, "store_mode_for_reads", lambda _root: True)
    with closing(sqlite3.connect(tmp_path / "pages.sqlite")) as db:
        db.execute("CREATE TABLE store_pages (path TEXT PRIMARY KEY)")
        db.executemany(
            "INSERT INTO store_pages VALUES (?)",
            ((f"Folder/Child/Page-{page:05d}.md",) for page in range(20_000)),
        )
        snapshot = read.StoreSnapshot(1, db)
        steps = 0

        def count_step():
            nonlocal steps
            steps += 1
            return 0

        db.set_progress_handler(count_step, 1)
        with read.pinned(root, snapshot):
            assert read.holds_folder(root, "Folder")
            assert not read.holds_folder(root, "Missing")
        assert steps < 250


def test_a_projection_that_lags_the_store_is_not_what_the_byte_readers_return(stored, writer):
    """A reader that returns the file that the projector has not yet rewritten, which is the
    previous version of a page that the service acknowledged."""
    write.commit(writer, put(ALPHA, EDITED))
    before = (stored / ALPHA).read_bytes()
    assert before != EDITED, "the disk must lag the store for this check to mean anything"
    assert vault_module.read_bounded_guarded_bytes(stored, ALPHA, limit=LIMIT)[0] == EDITED
    with_generation = vault_module.read_bounded_guarded_bytes_with_generation
    assert with_generation(stored, ALPHA, limit=LIMIT)[0] == EDITED
    assert vault_module.read_bytes_without_pinning(stored / ALPHA, stored) == EDITED
    assert reserved_paths.read_generic_bytes(stored, ALPHA).data == EDITED


def test_skill_inspection_reads_canonical_references_even_when_their_projections_are_wrong(stored, writer):
    from test_context_catalogue import _built

    from evermatter import skill_findings, skills_extension
    from evermatter.governance import principal

    folder = "Knowledge Base/Skills/example"
    page = f"{folder}/SKILL.md"
    reference = f"{folder}/steps.md"
    fixture = {
        page: b"---\nname: example\ndescription: Check the example.\n---\n\n1. Read the steps.\n",
        reference: b"# Steps\n",
    }
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "skill-reference", puts=tuple(
            write.PagePut(path, content) for path, content in fixture.items()
        ),
    ))
    (stored / reference).mkdir(parents=True, exist_ok=True)
    # Pin only the fixture build. Otherwise each catalogue path opens a new store reader.
    with read.request_snapshot(stored):
        _built(stored).close()

    owner = principal.owner_principal(surface="library")
    (skill,) = skills_extension.list_skills(stored, owner, None)["skills"]
    assert [resource["uri"] for resource in skill["resources"]] == [
        "skill://example/SKILL.md", "skill://example/steps.md",
    ]
    (content,) = skills_extension.read_skill_file(stored, owner, "example", "steps.md").contents
    assert content.content == fixture[reference].decode()

    (stored / page).write_bytes(b"Stale page\n" * 10_000)
    write.commit(writer, put(page, fixture[page].replace(b"Check the example.", b"Check the revised example.")))
    (updated,) = skills_extension.list_skills(stored, owner, None)["skills"]
    assert updated["frontmatter"]["description"] == "Check the revised example."

    findings, coverage, _ = skill_findings.check(stored)
    assert (findings, coverage) == ([], "complete")


def test_the_text_reader_bounds_a_stored_page_by_its_stored_size_not_its_files(stored, writer):
    """A text reader that takes its limit from the file: a stored page that grew refuses as over its
    limit, and a page that the projector has not written yet reads as missing."""
    grown = EDITED * 50
    assert len(grown) > (stored / ALPHA).stat().st_size
    write.commit(writer, put(ALPHA, grown))
    write.commit(writer, put(NEW, EDITED))
    assert not (stored / NEW).exists()
    assert vault_module.read_guarded_text(stored, stored / ALPHA)[0] == grown.decode()
    assert vault_module.read_guarded_text(stored, stored / NEW)[0] == EDITED.decode()


def test_a_bounded_store_read_refuses_an_oversize_page_before_selecting_its_body(stored, writer):
    write.commit(writer, put(ALPHA, EDITED * 50))

    def refuse_body(action, table, column, _database, _source):
        if action == sqlite3.SQLITE_READ and (table, column) == ("store_pages", "body"):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    with read.request_snapshot(stored), read.snapshot(stored) as view:
        view.connection.set_authorizer(refuse_body)
        try:
            with pytest.raises(vault_module.PathGuardError, match="over the .* read limit"):
                vault_module.read_bounded_guarded_bytes(stored, ALPHA, limit=len(EDITED))
            with pytest.raises(reserved_paths.ReservedPathLeafError) as refused:
                reserved_paths.read_generic_bytes(stored, ALPHA, max_bytes=len(EDITED))
            assert refused.value.code == "INPUT_TOO_LARGE"
            with pytest.raises(reserved_paths.ReservedPathLeafError) as refused:
                media_store.read_original_bytes(stored, ALPHA, max_bytes=len(EDITED))
            assert refused.value.code == "TOO_LARGE"
        finally:
            view.connection.set_authorizer(None)


def test_a_dotdot_spelling_reads_the_stored_page_and_a_symlink_never_names_a_page_by_its_target(
    stored, writer, tmp_path
):
    """A reader that judges containment by the spelling: a `..` path to a page reads the stale file
    in store mode, a link that leads out of the vault is taken for a page, and a link that stands at
    a stored page's path returns the link target's bytes in place of the page's."""
    write.commit(writer, put(ALPHA, EDITED))
    notes = stored / "Knowledge Base/Notes"
    outside = tmp_path / "Outside.md"
    outside.write_bytes(b"not a page of the vault\n")
    (notes / "Out.md").symlink_to(outside)
    (notes / "Link.md").symlink_to("Alpha.md")
    (stored / "Knowledge Base/Elsewhere").symlink_to(tmp_path)
    read_bytes = vault_module.read_bytes_without_pinning
    assert read_bytes(notes / ".." / "Notes" / "Alpha.md", stored) == EDITED
    # The store holds no page at the link's own path, and the link's target does not make one.
    with pytest.raises(FileNotFoundError):
        read_bytes(notes / "Link.md", stored)
    with pytest.raises(FileNotFoundError):
        read_bytes(notes / "Out.md", stored)
    # A folder link that leads out of the vault holds no page of it: the disk answers.
    leaving = stored / "Knowledge Base/Elsewhere/Outside.md"
    assert read_bytes(leaving, stored) == outside.read_bytes()
    # A link at a stored page's path: the store key decides at the leaf.
    (notes / "Alpha.md").unlink()
    (notes / "Alpha.md").symlink_to(outside)
    assert read_bytes(notes / "Alpha.md", stored) == EDITED


def test_a_page_the_store_deleted_reads_as_missing_though_its_file_is_still_on_disk(stored, writer):
    """A reader that brings a deleted page back from the file that the projector has not removed."""
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(BETA),)),
    )
    assert (stored / BETA).is_file()
    with pytest.raises(vault_module.PathGuardError) as guarded:
        vault_module.read_bounded_guarded_bytes(stored, BETA, limit=LIMIT)
    assert guarded.value.code == "PATH_GUARD_IO"
    with pytest.raises(reserved_paths.ReservedPathLeafError, match="MISSING"):
        reserved_paths.read_generic_bytes(stored, BETA)
    with pytest.raises(FileNotFoundError):
        vault_module.read_bytes_without_pinning(stored / BETA, stored)
    with pytest.raises(FileNotFoundError):
        vault_module.read_guarded_text(stored, stored / BETA)


def test_a_store_guard_refuses_after_a_store_commit_and_ignores_a_change_to_the_projection(
    stored, writer
):
    """A guard that compares the projection with the page that it read: it fails every write
    whose projection lags, and it misses a store commit that changed the page under it."""
    (stored / ALPHA).write_text("A person edited the projection.\n")
    data, guard = vault_module.read_bounded_guarded_bytes(stored, ALPHA, limit=LIMIT)
    assert data == stored_body(stored, ALPHA)
    guard.recheck(stored)
    write.commit(writer, put(ALPHA, EDITED))
    with pytest.raises(vault_module.PathGuardError) as refused:
        guard.recheck(stored)
    assert refused.value.code == "PATH_GUARD_CONTENT"


def test_a_store_guard_of_an_absent_page_refuses_once_a_commit_creates_the_page(stored, writer):
    """A create guard that passes after another writer made the page."""
    guard = vault_module.PathGuard.capture_store(stored, NEW)
    guard.recheck(stored)
    write.commit(writer, put(NEW, b"# Gamma\n"))
    with pytest.raises(vault_module.PathGuardError) as refused:
        guard.recheck(stored)
    assert refused.value.code == "PATH_GUARD_CHANGED"


def test_a_commit_stamps_its_rows_with_one_new_revision_and_leaves_the_transaction_chain_alone(
    stored, writer
):
    """A commit that reuses the chain position, which republishes the replica on every page
    write, or that stamps its pages, audit rows and intents with different revisions."""
    chain = rows(stored, "SELECT max(commit_seq) FROM txns")
    before = read.current_revision(stored)
    result = write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED,
            "test",
            puts=(write.PagePut(ALPHA, EDITED), write.PagePut(NEW, b"# Gamma\n")),
        ),
    )
    assert result.revision == before + 1
    assert set(result.written) == {ALPHA, NEW}
    assert rows(stored, "SELECT max(commit_seq) FROM txns") == chain
    # The migration's own audit row is seq 1; the commit's rows follow it.
    stamped = {
        *(r for (r,) in rows(stored, "SELECT revision FROM store_pages WHERE path = ?", ALPHA)),
        *(r for (r,) in rows(stored, "SELECT revision FROM store_pages WHERE path = ?", NEW)),
        *(r for (r,) in rows(stored, "SELECT revision FROM store_projection_queue")),
        *(r for (r,) in rows(stored, "SELECT revision FROM store_audit WHERE seq > 1")),
    }
    assert stamped == {result.revision}
    audit = rows(
        stored, "SELECT path, operation, origin FROM store_audit WHERE seq > 1 ORDER BY path"
    )
    assert audit == [
        (ALPHA, "write", write.Origin.GOVERNED.value),
        (NEW, "write", write.Origin.GOVERNED.value),
    ]


def test_two_commits_to_one_page_leave_one_intent_with_the_oldest_age_and_the_latest_revision(
    stored, writer, monkeypatch
):
    """A queue that keeps one intent per commit, so the projector writes a page twice, or one that
    restarts the intent's age at each commit, so a backlog never shows how old it is."""
    stamps = iter(("2030-01-01T00:00:01Z", "2030-01-01T00:00:02Z"))
    monkeypatch.setattr(write, "timestamp", lambda: next(stamps))
    first = write.commit(writer, put(ALPHA, EDITED))
    second = write.commit(writer, put(ALPHA, EDITED + b"More.\n"))
    queue = rows(stored, "SELECT path, revision, operation, queued_at FROM store_projection_queue")
    assert queue == [(ALPHA, second.revision, "write", "2030-01-01T00:00:01Z")]
    assert second.revision > first.revision


def test_a_commit_whose_expectation_fails_changes_nothing(stored, writer):
    """A read-modify-write that overwrites a page that another commit changed after it read."""
    stale = hashlib.sha256(stored_body(stored, ALPHA)).hexdigest()
    write.commit(writer, put(ALPHA, EDITED))
    revision = read.current_revision(stored)
    pages = rows(stored, "SELECT path, sha256 FROM store_pages ORDER BY path")
    with pytest.raises(write.StoreConflict) as refused:
        write.commit(
            writer,
            write.StoreChange(
                write.Origin.GOVERNED,
                "test",
                puts=(write.PagePut(ALPHA, b"lost update"), write.PagePut(NEW, b"# Gamma\n")),
                expect={ALPHA: write.Expect(sha256=stale)},
            ),
        )
    assert refused.value.path == ALPHA
    assert read.current_revision(stored) == revision
    assert rows(stored, "SELECT path, sha256 FROM store_pages ORDER BY path") == pages


MOVED = "Knowledge Base/Notes/Moved.md"


def move(src, dst):
    return write.StoreChange(write.Origin.GOVERNED, "tidy", moves=(write.PageMove(src, dst),))


def queue(root):
    return rows(root, "SELECT path, operation, from_path FROM store_projection_queue ORDER BY path")


def test_a_moved_page_gives_each_side_an_audit_row_and_one_move_intent(stored, writer):
    """A move that leaves the old file in the vault, records only one of its two paths, or queues
    the rename as a delete and a write that cannot keep the file's identity."""
    body = stored_body(stored, BETA)
    write.commit(writer, move(BETA, MOVED))
    assert rows(
        stored, "SELECT path, body FROM store_pages WHERE path IN (?, ?)", BETA, MOVED
    ) == [(MOVED, body)]
    assert queue(stored) == [(MOVED, "move", BETA)]
    audited = rows(
        stored, "SELECT path, from_path FROM store_audit WHERE operation = 'move' ORDER BY seq"
    )
    assert audited == [(BETA, None), (MOVED, BETA)]


def test_a_later_change_to_a_moved_page_leaves_its_old_file_to_be_deleted(stored, writer):
    """A queue that forgets the old path once the new page changes, so the old file survives."""
    write.commit(writer, move(BETA, MOVED))
    write.commit(writer, put(MOVED, EDITED))
    assert queue(stored) == [(BETA, "delete", None), (MOVED, "write", None)]


def test_a_new_page_at_a_moved_pages_old_path_is_never_renamed_away(stored, writer):
    """A queue that keeps the move, so the projector renames the page that now lives at the old path."""
    write.commit(writer, move(BETA, MOVED))
    write.commit(writer, put(BETA, EDITED))
    assert queue(stored) == [(BETA, "write", None), (MOVED, "write", None)]


def manifest(root):
    return rows(root, "SELECT path, sha256, revision FROM store_manifest ORDER BY path")


def adopt(root, writer, rel, body):
    """Commit a page whose file already holds ``body``, as the importer adopts a person's edit."""
    (root / rel).write_bytes(body)
    mtime = (root / rel).stat().st_mtime_ns
    return write.commit(
        writer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "adopted", puts=(write.PagePut(rel, body, mtime),)
        ),
    )


def move_on_disk(src, dst):
    return write.StoreChange(
        write.Origin.GOVERNED, "tidy", moves=(write.PageMove(src, dst, on_disk=True),)
    )


def test_a_binary_recorded_again_after_its_delete_is_not_unlinked_by_the_queued_removal(
    stored, writer
):
    """A queue that keeps the removal of a binary that the store records again, so the projector
    unlinks a file that exists."""
    sha, size = rows(stored, "SELECT sha256, size FROM store_binaries WHERE path = ?", DIAGRAM)[0]
    removal = write.StoreChange(
        write.Origin.GOVERNED, "test", binary_deletes=(write.BinaryDelete(DIAGRAM),)
    )
    write.commit(writer, removal)
    assert queue(stored) == [(DIAGRAM, "delete", None)]
    again = write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(DIAGRAM, sha, size),)
    )
    write.commit(writer, again)
    assert queue(stored) == []


def test_an_on_disk_move_of_a_page_whose_latest_bytes_are_not_projected_is_refused(stored, writer):
    """A move that carries the manifest row of old bytes onto a page that holds newer ones: the page
    then reads as projected, and an outside edit that expects a projected page overwrites bytes that
    the file never received."""
    write.commit(writer, put(ALPHA, EDITED))
    before = manifest(stored)
    (stored / ALPHA).rename(stored / MOVED)
    with pytest.raises(write.StoreConflict) as refused:
        write.commit(writer, move_on_disk(ALPHA, MOVED))
    assert refused.value.path == ALPHA
    assert queue(stored) == [(ALPHA, "write", None)]
    assert manifest(stored) == before


def test_an_on_disk_move_onto_a_path_with_a_queued_delete_cancels_that_delete(stored, writer):
    """A queue that keeps the delete of a path that the move just filled, so the projector unlinks
    the moved file."""
    write.commit(writer, put(MOVED, EDITED))
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(MOVED),)),
    )
    assert queue(stored) == [(MOVED, "delete", None)]
    (stored / BETA).rename(stored / MOVED)
    write.commit(writer, move_on_disk(BETA, MOVED))
    assert queue(stored) == []
    expect = {MOVED: write.Expect(projected=True)}
    write.commit(writer, put(MOVED, EDITED, expect=expect))


def test_an_on_disk_move_onto_a_path_that_the_manifest_records_is_a_conflict(stored, writer):
    """A commit that fails with a database integrity error, which no caller handles, in place of
    the conflict that tells it to adopt the file."""
    adopt(stored, writer, MOVED, EDITED)
    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(MOVED),)),
    )
    with pytest.raises(write.StoreConflict) as refused:
        write.commit(writer, move_on_disk(BETA, MOVED))
    assert refused.value.path == MOVED


def test_a_put_of_bytes_already_on_disk_records_the_manifest_and_queues_nothing(stored, writer):
    """An import that queues a projection of bytes the file already holds, or that leaves the
    manifest on the previous revision so the file reads as an outside edit."""
    (stored / ALPHA).write_bytes(EDITED)
    mtime = (stored / ALPHA).stat().st_mtime_ns
    result = write.commit(
        writer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "adopted", puts=(write.PagePut(ALPHA, EDITED, mtime),)
        ),
    )
    manifest = rows(
        stored, "SELECT sha256, size, mtime_ns, revision FROM store_manifest WHERE path = ?", ALPHA
    )
    assert manifest == [(hashlib.sha256(EDITED).hexdigest(), len(EDITED), mtime, result.revision)]
    assert rows(stored, "SELECT count(*) FROM store_projection_queue") == [(0,)]
    assert rows(stored, "SELECT operation, origin FROM store_audit WHERE path = ?", ALPHA) == [
        ("import", write.Origin.OUTSIDE_EDITOR.value)
    ]


def test_a_path_the_store_does_not_own_is_refused_before_anything_is_written(stored, writer):
    """A commit that stores a file of another owner, or a binary as a page."""
    revision = read.current_revision(stored)
    for rel in ("Archive/Outside.md", DIAGRAM):
        with pytest.raises(OpError, match=write.NOT_OWNED):
            write.commit(writer, put(rel, b"x"))
    assert read.current_revision(stored) == revision


def test_a_refresh_of_a_page_path_the_store_holds_no_row_for_derives_the_files_rows(
    stored, writer
):
    """A refresh refused for every page path: a file at a page path that no ``store_pages`` row
    holds is disk-owned, so its refresh derives rows from the file as an unowned file's does. Once
    a governed write holds the page, a refresh for it is refused again."""
    loose = "Knowledge Base/Notes/Loose.md"
    (stored / loose).write_bytes(b"# Loose\n\nA page file the store never took, citing [[Alpha]].\n")
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside change to a file that the store does not own",
            refresh=(loose,),
        ),
    )
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", loose) == []
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", loose) != []
    with read.snapshot(stored) as snapshot:
        links = trusted_views.source(snapshot.connection, "inbound_links")
        assert snapshot.connection.execute(
            f"SELECT raw_target FROM {links} WHERE source_path = ?", (loose,),
        ).fetchall() == [("Alpha",)]

    write.commit(writer, put(loose, b"# Loose\n\nOwned now, citing nobody.\n"))
    with pytest.raises(OpError, match=write.NOT_OWNED):
        write.commit(
            writer,
            write.StoreChange(write.Origin.OUTSIDE_EDITOR, "same", refresh=(loose,)),
        )


def test_a_path_that_spells_a_parent_a_backslash_or_an_empty_folder_is_refused_before_a_write(
    stored, writer
):
    """A commit that stores a page under a spelling that no reader can ask for, or that names
    another page: the page then exists twice, under two keys."""
    revision = read.current_revision(stored)
    for rel in (
        "Knowledge Base/Notes/../Notes/Alpha.md",
        "Knowledge Base\\Notes\\Gamma.md",
        "Knowledge Base/Notes//Gamma.md",
    ):
        with pytest.raises(OpError, match=write.NOT_OWNED):
            write.commit(writer, put(rel, b"x"))
    assert read.current_revision(stored) == revision


def _commit_and_die(environment, root, log):
    """One commit in a fresh interpreter that the operating system kills at the revision step."""
    os.environ.clear()
    os.environ.update(environment)
    path = connection.store_path(root)
    with connection.open_writer(path, lease_check=lambda: True) as handle:

        def trace(statement):
            with open(log, "a") as record:
                record.write(statement.split("(")[0].strip() + "\n")
            if statement.startswith("UPDATE store_mode SET revision"):
                kill_self()

        handle.connection.set_trace_callback(trace)
        write.commit(
            CollectionWriter(root, handle),
            write.StoreChange(
                write.Origin.GOVERNED,
                "killed",
                puts=(write.PagePut(ALPHA, EDITED), write.PagePut(NEW, b"# Gamma\n")),
            ),
        )
    os._exit(0)


def test_a_kill_inside_a_commit_leaves_the_pages_audit_intents_and_revision_all_old(
    stored, tmp_path
):
    """A torn page-table commit: new pages with the old revision, or intents for pages that were
    never stored."""
    tables = (
        "SELECT path, sha256, revision FROM store_pages ORDER BY path",
        "SELECT seq, path, operation FROM store_audit ORDER BY seq",
        "SELECT path, revision, operation FROM store_projection_queue",
        "SELECT mode, revision FROM store_mode",
    )
    before = [rows(stored, sql) for sql in tables]
    log = tmp_path / "statements.log"
    child = multiprocessing.get_context("spawn").Process(
        target=_commit_and_die, args=(dict(os.environ), stored, str(log))
    )
    child.start()
    child.join(180)
    assert child.exitcode == KILLED
    ran = log.read_text().splitlines()
    assert any(line.startswith("INSERT INTO store_pages") for line in ran) and any(
        line.startswith("INSERT INTO store_audit") for line in ran
    ), "the kill must land after the commit wrote its rows for this check to mean anything"
    assert [rows(stored, sql) for sql in tables] == before
    with closing(sqlite3.connect(connection.store_path(stored))) as database:
        assert database.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_a_reader_does_not_parse_the_state_manifest_again_while_it_is_unchanged(vault, monkeypatch):  # noqa: F811
    """A reader that parses the manifest on every page read: a file-mode vault then pays for the
    parse on each read, which is several times the cost of the read."""
    assert read.serves(vault, ALPHA) is False
    parsed = []
    real = state_migration._read_manifest_bytes

    def counting(path):
        parsed.append(path)
        return real(path)

    monkeypatch.setattr(state_migration, "_read_manifest_bytes", counting)
    for _ in range(20):
        assert read.serves(vault, ALPHA) is False
    assert parsed == []


def test_a_reader_follows_the_manifest_through_an_activation_and_a_rollback(vault, tmp_path):  # noqa: F811
    """A reader that keeps its answer past a change of the manifest: it serves the lagging file
    after an activation, or the store after a rollback."""
    assert read.serves(vault, ALPHA) is False
    assert migrate_apply(vault) == 0
    assert read.serves(vault, ALPHA) is True
    assert rollback_apply(vault, tmp_path / "export") == 0
    assert read.serves(vault, ALPHA) is False


def test_a_short_id_names_a_page_that_only_the_store_holds(stored, writer):
    """A page an agent just saved is in the store before its file is written; its short id must still resolve."""
    from evermatter import memory_refs, page_ids, page_names

    identity = "33333333-3333-4333-8333-333333333333"
    text = f"---\ntitle: Gamma\ntype: note\nexomem_id: {identity}\n---\n# Gamma\n\nOnly the store holds this page.\n"
    write.commit(writer, put(NEW, text.encode()))
    assert not (stored / NEW).exists()
    short_id = page_ids.page_id(identity, NEW, vault_module.content_hash(text))

    assert page_names.memory_ref_of_id(stored, short_id) == memory_refs.memory_ref(identity)
    assert page_names.memory_ref_of_id(stored, "zzzzzzz.zzzz") is None
