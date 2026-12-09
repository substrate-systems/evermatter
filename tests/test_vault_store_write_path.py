"""A governed write to a store-mode vault commits in the store and writes no Markdown.

OpenSpec make-vault-store-canonical tasks 2.2 and 2.3. The vault is the migration suite's generated
vault in store mode. The fixture binds the writer as the store thread does. The projector is off,
so every answer comes from the store.
"""

from __future__ import annotations

import hashlib
import io
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager

import pytest
from test_artifact_census_publication import _gate, _withhold_from_external
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_media_store import selected_store as selected_store
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, DIAGRAM_BYTES, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_workflow_contracts import _proposal as workflow_contract_proposal

from evermatter import (
    bm25,
    commands,
    curation,
    curation_witness,
    deferred_index,
    mode,
    note,
    request_budget,
    workflow_contracts,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview, runtime
from evermatter.curation import CurationError
from evermatter.governance import artifact_census
from evermatter.vault_store import availability, derivation, projection, read, verify, write
from evermatter.vault_store import batch as store_batch
from evermatter.vault_store import mode as store_mode

GAMMA = "Knowledge Base/Notes/Gamma.md"
OUTSIDE = "Outside/Loose.md"
GAMMA_TEXT = (
    "---\ntitle: Gamma\ntype: note\n---\n# Gamma\n\nThe harbour master keeps the tide ledger.\n"
)
LINKING_ALPHA = (
    "---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\n"
    "The lighthouse keeper logs the tide in [[Gamma]].\n"
)


@pytest.fixture
def served(stored, writer):  # noqa: F811
    """The vault with the store thread's writer bound: where a store-mode batch may commit."""
    token = preview._BOUND.set((stored.resolve(), writer, False))
    try:
        yield stored
    finally:
        preview._BOUND.reset(token)


def tree(root):
    """Every file under the vault with its bytes, to prove that a write changed none."""
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


def store_rows(root, sql, *arguments):
    """Rows of the store's tables, read whole: an unguarded reader, which the store guard would deny these tables."""
    with closing(connection.open_reader(connection.store_path(root), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def revision(root):
    return store_rows(root, "SELECT revision FROM store_mode")[0][0]


def commits_since(root, start):
    """The canonical commits after revision ``start``. Each writes audit rows; a derivation that
    moves the revision after one writes none."""
    return store_rows(root, "SELECT COUNT(DISTINCT revision) FROM store_audit WHERE revision > ?", start)[0][0]


def bm25_paths(root, word):
    """The pages that the store's own full-text rows match for ``word``, best first."""
    stems = " OR ".join(f'"{token}"' for token in bm25.tokenize(word, query=True))
    return [
        path
        for (path,) in store_rows(
            root,
            "SELECT p.path FROM fts JOIN pages p ON p.rowid = fts.rowid "
            "WHERE fts MATCH ? ORDER BY bm25(fts), p.path",
            stems,
        )
    ]


def edge_targets(root, source):
    """The destinations of every graph edge that starts in ``source``."""
    return {
        target
        for (target,) in store_rows(
            root, "SELECT dst_page_key FROM graph_edges WHERE source_path = ?", source
        )
    }


def planned(root, rel, text, **keywords):
    return vault_module.PlannedWrite(root / rel, text, **keywords)


def test_source_metadata_between_request_checkouts_uses_canonical_store_without_a_projection(served, writer):  # noqa: F811
    from evermatter import memory_refs, source_custody, writer_lease

    reference = memory_refs.memory_ref(memory_refs.new_id())
    manager = writer_lease.active_manager()
    with preview.preview_store(served, writer.handle) as access:
        saved_connection = access.connection
        with manager.mutation_guard(served, operation="enroll_test_source"):
            with preview.source_metadata_phase(served).source_metadata():
                assert manager._store_borrowers == {}
                assert not writer.connection.in_transaction
                source_custody.publish(served, source_custody.prepare_enrollment(
                    served, reference=reference, source_hash="1" * 64))
                admissions = source_custody.reserve_dependencies(served, [reference],
                    producer=source_custody.OwnerLocator(owner="collection_records", locator="test-store", version="2"),
                    operation_id="test-operation", checkpoint="before:test-operation")
                source_custody.begin_dependency_effect(served, admissions)
            manifest, _ = source_custody.read_manifest(served, reference)
            assert manifest.dependency_epochs["collection_records"].revision == 2
        with pytest.raises(connection.CollectionStoreError, match="CHECKOUT_CLOSED"):
            saved_connection.execute("SELECT 1")
        assert access.connection.execute("SELECT 1").fetchone() == (1,)
    assert not source_custody.manifest_path(served, reference).exists()


def test_source_capture_stores_sealed_original_declarations_without_manifest_files(
        served, writer, source_schema, selected_store, monkeypatch):  # noqa: F811
    from test_media_store import _offload

    from evermatter import add, media_bindings, media_store, source_custody, writer_lease

    monkeypatch.setenv("EVERMATTER_SOURCE_ERASURE_POLICY", '{"enabled_systems":["archive"]}')
    original = b"Sealed transcript retained by the canonical store.\n"
    manager = writer_lease.active_manager()
    with manager.mutation_guard(served):
        saved = add.add(served, source_schema, title="Stored attachment", content="", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(original), "transcript.txt", "text/plain"),
            source_identity={"system": "archive", "record_id": "stored-attachment", "revision": "one"})
        manifest, _ = source_custody.read_manifest(served, saved.ref)
        assert manifest.publication == "published"
        assert manifest.originals == (source_custody.OriginalBinding(
            sha256=hashlib.sha256(original).hexdigest(), size=len(original)),)
    assert (served / saved.artifact_path).read_bytes() == original
    assert not source_custody.manifest_path(served, saved.ref).exists()
    with read.snapshot(served) as view:
        assert view.page(saved.path).body
    retained, _ = source_custody.read_manifest(served, saved.ref)
    assert retained.originals == manifest.originals
    path = served / saved.artifact_path
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(served)
    _offload(served, path)
    assert media_store.evict(served, path)
    writer.connection.execute("BEGIN")
    try:
        with pytest.raises(OpError, match="SOURCE_CUSTODY_BOUNDARY_REQUIRED"):
            with media_store.open_original(served, path):
                pytest.fail("a caller-owned SQL transaction cannot hold original acquisition")
        assert writer.connection.in_transaction
        assert not path.exists()
    finally:
        writer.connection.rollback()
    with media_store.open_original(served, path) as hydrated:
        assert hydrated.stream.read() == original
    assert not source_custody.manifest_path(served, saved.ref).exists()


def test_unenrolled_original_hydration_preserves_a_callers_sql_transaction(
        served, writer, source_schema, selected_store, monkeypatch):  # noqa: F811
    from test_media_store import _offload

    from evermatter import add, media_bindings, media_store, source_custody, writer_lease

    monkeypatch.delenv("EVERMATTER_SOURCE_ERASURE_POLICY", raising=False)
    original = b"Ordinary original with Source custody disabled.\n"
    with writer_lease.active_manager().mutation_guard(served):
        saved = add.add(served, source_schema, title="Ordinary attachment", content="", source_type="session",
            artifact=add.SourceArtifact(io.BytesIO(original), "ordinary.txt", "text/plain"))
    assert source_custody.read_manifest(served, saved.ref)[0] is None
    path = served / saved.artifact_path
    # The watcher's reconcile thread makes the allowance's projection current; this test runs no watcher.
    assert media_bindings.recover(served)
    _offload(served, path)
    assert media_store.evict(served, path)
    writer.connection.execute("BEGIN")
    try:
        with media_store.open_original(served, path) as hydrated:
            assert hydrated.stream.read() == original
        assert writer.connection.in_transaction
    finally:
        writer.connection.rollback()
    assert source_custody.read_manifest(served, saved.ref)[0] is None


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_create_note_is_searchable_and_linked_when_it_returns_and_writes_no_markdown(
    served, monkeypatch
):
    """A write acknowledged before its rows are: the note returns and a search misses it."""
    # Under the service profile a write once queued a semantic receipt that no turn reads.
    monkeypatch.setattr(mode, "service_profile_enabled", lambda: True)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    before = tree(served)
    receipts = deferred_index.snapshot(served)
    result = commands.op_remember(
        served,
        title="Quokka census",
        status="draft",
        content="## Observations\n\n- [finding] The quokka population grew near [[Alpha]].\n",
        summary="A census finding for the test rig.",
    )
    created = result["path"]
    # The write also files the page in the Knowledge Base index and log, which hold its title.
    assert created in bm25_paths(served, "quokka")
    assert f"file:{ALPHA}" in edge_targets(served, created)
    assert store_rows(served, "SELECT 1 FROM identities WHERE path = ?", created)
    assert tree(served) == before, "a store-mode write must change no Markdown byte on disk"
    assert not (served / created).exists()
    assert deferred_index.snapshot(served) == receipts, "the drain follows audit rows, not receipts"


def test_census_refresh_keeps_withheld_names_of_pages_still_awaiting_projection(served):
    _withhold_from_external(served, "Notes/**")
    assert artifact_census.rebuild_published(served, eager=True)
    created = commands.op_remember(
        served,
        title="Quokka transit schedule",
        status="draft",
        content="## Observations\n\n- [finding] The quokka visits the depot before sunrise.\n",
        summary="A synthetic finding for the field test.",
    )["path"]
    text = f"See {os.path.basename(created)}."
    assert not (served / created).exists()
    assert _gate(served, text) == "See [withheld]."

    assert artifact_census.rebuild_published(served, eager=True)
    assert _gate(served, text) == "See [withheld]."

    artifact_census.withdraw(served)
    assert _gate(served, text) == "See [withheld]."
    assert artifact_census.rebuild_published(served, eager=True)
    assert _gate(served, text) == "See [withheld]."


def test_census_withholds_a_page_recreated_after_the_rebuild_walk(served, writer, monkeypatch):  # noqa: F811
    _withhold_from_external(served, "Notes/**")
    path = served / GAMMA
    text = f"See {path.name}."

    def create():
        vault_module.batch_atomic_write(
            [planned(served, GAMMA, GAMMA_TEXT, create_only=True)],
            vault_root=served,
            post_commit_fanout=False,
        )

    create()
    assert artifact_census.rebuild_published(served, eager=True)
    assert _gate(served, text) == "See [withheld]."
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(GAMMA),),
    ))
    walk = artifact_census._walk_census

    def recreate_after_walk(root, **options):
        census = walk(root, **options)
        assert GAMMA not in census.by_path.get(GAMMA.casefold(), ())
        create()
        assert not path.exists()
        return census

    with monkeypatch.context() as patch:
        patch.setattr(artifact_census, "_walk_census", recreate_after_walk)
        assert artifact_census.rebuild_published(served, eager=True)

    assert _gate(served, text) == "See [withheld]."


def test_a_busy_store_census_returns_a_typed_release_outcome_within_the_allowance(stored, monkeypatch):  # noqa: F811
    _withhold_from_external(stored, "Notes/**")
    artifact_census.withdraw(stored)
    original = read.snapshot
    budget = request_budget.RequestBudget(seconds=30.0)
    entered = []

    @contextmanager
    def hold_during_census(root, **options):
        if options.get("holder") != "artifact-census":
            with original(root, **options) as view:
                yield view
            return
        with closing(sqlite3.connect(connection.store_path(root), timeout=0)) as locker:
            locker.execute("PRAGMA locking_mode=EXCLUSIVE")
            locker.execute("BEGIN EXCLUSIVE")
            entered.append(time.monotonic())
            budget.deadline = entered[0] + 0.1
            with original(root, **options) as view:
                yield view

    with monkeypatch.context() as patch:
        patch.setattr(read, "snapshot", hold_during_census)
        with request_budget.checking(request_budget.ReadCheckpoint(budget)):
            with pytest.raises((request_budget.ReadBudgetExhausted, OpError)) as held:
                _gate(stored, "See Alpha.md.")
    assert entered and time.monotonic() - entered[0] < 1.0
    if isinstance(held.value, OpError):
        assert held.value.code == "COLLECTION_STORE_BUSY"
    assert _gate(stored, "See Alpha.md.") == "See [withheld]."


def test_a_busy_cold_store_mode_check_respects_the_census_allowance(stored):  # noqa: F811
    _withhold_from_external(stored, "Notes/**")
    artifact_census.withdraw(stored)
    store_mode.forget_read_mode(stored)

    with closing(sqlite3.connect(connection.store_path(stored), timeout=0)) as locker:
        locker.execute("PRAGMA locking_mode=EXCLUSIVE")
        locker.execute("BEGIN EXCLUSIVE")
        started = time.monotonic()
        check = request_budget.ReadCheckpoint(request_budget.RequestBudget(seconds=0.1, entry=started))
        with request_budget.checking(check):
            with pytest.raises((request_budget.ReadBudgetExhausted, OpError)) as held:
                artifact_census.request_census(stored)
        assert time.monotonic() - started < 1.0
        if isinstance(held.value, OpError):
            assert held.value.code == "COLLECTION_STORE_BUSY"

    assert _gate(stored, "See Alpha.md.") == "See [withheld]."


def test_a_batch_that_fails_after_its_commit_point_reports_each_stored_note_as_written(
    served, monkeypatch
):
    """The commit holds the pages and no file does yet. A failure after it that reads as a refusal
    sends the caller to create each note again, which finds its page taken."""

    def prepared(title, finding):
        arguments = {
            "title": title,
            "note_type": "insight",
            "status": "draft",
            "content": f"## Observations\n\n- [finding] {finding}\n",
            "summary": "A census finding for the test rig.",
        }
        draft = note.note(served, validate_only=True, **arguments)
        return note.note(
            served,
            draft_id=draft.draft_id,
            draft_hash=draft.draft_hash,
            draft_token=draft.draft_token,
            _return_prepared=True,
            _defer_navigation=True,
            **arguments,
        )

    notes = [
        prepared("Reef census", "The reef census counted more terns."),
        prepared("Marsh census", "The marsh census counted fewer herons."),
    ]

    def census_fails(_root, _replaced):
        raise RuntimeError("injected failure after the commit point")

    monkeypatch.setattr(artifact_census, "note_created", census_fails)

    outcomes = note.commit_prepared_notes(served, notes)

    assert [str(outcome) for outcome in outcomes] == ["injected failure after the commit point"] * 2
    for item in notes:
        assert store_rows(served, "SELECT 1 FROM store_pages WHERE path = ?", item.destination)
        assert not (served / item.destination).exists()


def test_a_saved_workflow_contract_is_inventoried_while_its_file_is_unwritten(served):
    """A contract page that the commit stores has no file until the projector writes it. An inventory
    that lists the contract folder's files reports no contract, and a save of the same title would
    miss the page it replaces."""
    saved = workflow_contracts.save_contract(
        served, workflow_contracts.parse_proposal(workflow_contract_proposal()), why="reviewed"
    )
    assert not (served / saved["path"]).exists()

    inventory = workflow_contracts.inventory_contracts(served)

    assert inventory["valid"] is True
    assert [item["key"] for item in inventory["summaries"]] == ["software-delivery"]
    inspected = workflow_contracts.inspect_contract(served, "software-delivery")
    assert inspected["content_hash"] == saved["content_hash"]


def test_a_new_page_resolves_the_links_that_wait_for_its_title_and_a_delete_unresolves_them(
    served,
    writer,  # noqa: F811
):
    """Links to a title that stay unresolved once the page exists, or resolved after it goes."""
    vault_module.batch_atomic_write(
        [planned(served, ALPHA, LINKING_ALPHA)], vault_root=served, post_commit_fanout=False
    )
    waiting = edge_targets(served, ALPHA)
    assert f"file:{GAMMA}" not in waiting

    vault_module.batch_atomic_write(
        [planned(served, GAMMA, GAMMA_TEXT, create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    assert f"file:{GAMMA}" in edge_targets(served, ALPHA)

    write.commit(
        writer,
        write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(GAMMA),)),
    )
    assert edge_targets(served, ALPHA) == waiting
    assert not store_rows(served, "SELECT 1 FROM pages WHERE path = ?", GAMMA)


def test_store_page_writes_replace_and_delete_the_authored_row_key_projection(served, writer):  # noqa: F811
    """Store commits must maintain the same row-key facts as a file-built catalogue."""
    text = (
        "---\ntype: note\n---\n# Gamma\n\n## Claim\n- asserted_by: Survey team\n"
        "- modality: must\n\nThe beacon must remain lit.\n"
    )
    vault_module.batch_atomic_write(
        [planned(served, GAMMA, text, create_only=True)], vault_root=served, post_commit_fanout=False,
    )
    query = "SELECT row_key FROM unit_row_keys WHERE parent_path = ? ORDER BY row_key"
    assert store_rows(served, query, GAMMA) == [("asserted_by",), ("modality",)]
    revision_query = "SELECT revision FROM unit_revisions WHERE parent_path = ?"
    old_revision = store_rows(served, revision_query, GAMMA)
    # Warm the public unit statistics before deletion, so recreation must discard the old contribution.
    def units():
        hits = commands.op_ask_memory(
            served, query="", mode="keyword", scope="kb-only", result_level="unit",
            filters={"unit.kind": {"$eq": "claim"}}, limit=50, graph=False,
        )["hits"]
        return [hit for hit in hits if hit["parent_path"] == GAMMA]

    assert len(units()) == 1

    vault_module.batch_atomic_write(
        [planned(served, GAMMA, text.replace("- modality: must\n", ""))],
        vault_root=served, post_commit_fanout=False,
    )
    assert store_rows(served, query, GAMMA) == [("asserted_by",)]
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", deletes=(write.PageDelete(GAMMA),),
    ))
    assert store_rows(served, query, GAMMA) == []
    assert store_rows(served, revision_query, GAMMA) == []
    assert units() == []
    replacement = text.replace("The beacon must remain lit.", "The harbour lamp stays dark.")
    replacement += "\n## Claim\n\nThe tide keeps rising.\n"
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test", puts=(write.PagePut(GAMMA, replacement.encode()),),
    ))
    assert store_rows(served, revision_query, GAMMA) != old_revision
    recreated = units()
    assert len(recreated) == 2
    assert all("The beacon must remain lit." not in hit["excerpt"] for hit in recreated)


def test_a_batch_commits_its_pages_at_one_revision(served):
    """A reader between two pages of one batch: the pages commit together, at one revision."""
    start = revision(served)
    vault_module.batch_atomic_write(
        [
            planned(served, GAMMA, GAMMA_TEXT, create_only=True),
            planned(served, ALPHA, LINKING_ALPHA),
        ],
        vault_root=served,
        post_commit_fanout=False,
    )
    assert store_rows(
        served,
        "SELECT DISTINCT revision FROM store_audit WHERE path IN (?, ?) AND revision > ?",
        GAMMA,
        ALPHA,
        start,
    ) == [(start + 1,)]
    with read.snapshot(served) as view:
        assert view.page(GAMMA).body == GAMMA_TEXT.encode()
        assert view.page(ALPHA).body == LINKING_ALPHA.encode()


def test_a_stale_expected_hash_raises_the_file_mode_error_and_commits_nothing(served):
    """A caller that branches on the file-mode error and meets the store's own conflict class."""
    start = revision(served)
    with pytest.raises(vault_module.ContentHashMismatchError):
        vault_module.batch_atomic_write(
            [planned(served, ALPHA, LINKING_ALPHA, expected_hash=sha("not the stored bytes"))],
            vault_root=served,
            post_commit_fanout=False,
        )
    assert revision(served) == start
    assert bm25_paths(served, "Gamma") == []


def test_a_create_only_page_that_the_store_holds_raises_the_file_mode_error(served):
    """A create that overwrites a page that only the store holds, as its file does not exist."""
    vault_module.batch_atomic_write(
        [planned(served, GAMMA, GAMMA_TEXT, create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    start = revision(served)
    with pytest.raises(vault_module.CreateOnlyConflict):
        vault_module.batch_atomic_write(
            [planned(served, GAMMA, "# Another Gamma\n", create_only=True)],
            vault_root=served,
            post_commit_fanout=False,
        )
    assert revision(served) == start


def test_a_stale_guard_raises_the_guard_error_that_callers_retry_on(served, writer):  # noqa: F811
    """A guard error that changes its code in store mode, so a caller's retry branch never runs."""
    guard = vault_module.PathGuard.capture_store(served, ALPHA)
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.GOVERNED, "test", puts=(write.PagePut(ALPHA, b"# Alpha, changed\n"),)
        ),
    )
    start = revision(served)
    with pytest.raises(vault_module.PathGuardError) as refused:
        vault_module.batch_atomic_write(
            [planned(served, ALPHA, LINKING_ALPHA, guard=guard)],
            vault_root=served,
            post_commit_fanout=False,
        )
    assert refused.value.code == "PATH_GUARD_CONTENT"
    assert revision(served) == start


def test_a_page_changed_between_the_check_and_the_commit_commits_nothing(served, writer):  # noqa: F811
    """A stale batch that wins the race against a competing commit, as only the early check ran."""
    stored_alpha = read.owned_bytes(served, ALPHA)
    raced = []

    def competing_commit():
        # Runs after the batch's own check and before its commit, as another request's commit would.
        if not raced:
            raced.append(1)
            write.commit(
                writer,
                write.StoreChange(
                    write.Origin.GOVERNED, "race", puts=(write.PagePut(ALPHA, b"# Alpha, raced\n"),)
                ),
            )

    with pytest.raises(vault_module.PathGuardError) as refused:
        vault_module.batch_atomic_write(
            [
                planned(
                    served,
                    ALPHA,
                    LINKING_ALPHA,
                    expected_hash=hashlib.sha256(stored_alpha).hexdigest(),
                )
            ],
            vault_root=served,
            post_commit_fanout=False,
            _validate_prepared_bindings=competing_commit,
        )
    assert refused.value.code == "PATH_GUARD_CHANGED"
    assert read.owned_bytes(served, ALPHA) == b"# Alpha, raced\n"


def test_a_failure_while_deriving_keeps_the_page_and_reports_it_failed(served, writer, monkeypatch):  # noqa: F811
    """A page whose rows cannot be derived: the page stays, status names the failure, and a retry
    that succeeds makes the rows current."""

    def fail(*_arguments, **_keywords):
        raise RuntimeError("derivation failed")

    with monkeypatch.context() as patch:
        patch.setattr("evermatter.lexstore.write_page_rows", fail)
        write.commit(
            writer,
            write.StoreChange(
                write.Origin.GOVERNED, "test", puts=(write.PagePut(GAMMA, GAMMA_TEXT.encode()),)
            ),
        )
        assert read.owned_bytes(served, GAMMA) == GAMMA_TEXT.encode()
        assert store_batch.row_report("upsert", [GAMMA], root=served).components[0].outcome == "deferred"
        for _retry in range(derivation.ATTEMPTS - 1):
            derivation.started(served.resolve(), writer)
            derivation.drain(served.resolve(), writer)
        figures = store_mode.status(served)
        assert (figures["derived"], figures["derived_failed"]) == ("failed", 1)
        assert figures["derived_failed_by_code"] == {derivation.FAILED: 1}
        report = store_batch.row_report("upsert", [GAMMA], root=served)
        assert {component.outcome for component in report.components} == {"failed"}
        assert bm25_paths(served, "harbour") == []

    derivation.started(served.resolve(), writer)
    derivation.drain(served.resolve(), writer)
    assert store_mode.status(served)["derived"] == "current"
    assert bm25_paths(served, "harbour") == [GAMMA]


@pytest.mark.parametrize("failing_step", ["bindings", "commit"])
def test_a_mixed_batch_that_fails_after_its_files_are_published_restores_them_and_can_retry(
    served, monkeypatch, failing_step
):
    """A retry that meets the files a failed batch left, and refuses them as already created."""
    payload = bytes(range(64))
    diagram = "Knowledge Base/Notes/second.bin"
    probe = "Outside/Probe.md"
    failing = [True]
    bindings_calls = []

    def bindings():
        bindings_calls.append(1)
        # The first call is the check before any file is published, the second the check after.
        if failing_step == "bindings" and failing[0] and len(bindings_calls) == 2:
            raise RuntimeError("a binding changed after publication")

    enqueue = derivation.enqueue

    def commit_step(*arguments, **keywords):
        if failing_step == "commit" and failing[0]:
            raise RuntimeError("the commit failed")
        return enqueue(*arguments, **keywords)

    monkeypatch.setattr(derivation, "enqueue", commit_step)

    def mixed_batch():
        return vault_module.batch_atomic_write(
            [
                planned(served, GAMMA, GAMMA_TEXT, create_only=True),
                vault_module.PlannedWrite(
                    served / diagram,
                    vault_module.PreparedBinaryContent(
                        io.BytesIO(payload), len(payload), hashlib.sha256(payload).hexdigest()
                    ),
                    create_only=True,
                    expected_hash=vault_module.MISSING_CONTENT_HASH,
                ),
                planned(served, probe, "# Probe\n\nA page outside the Knowledge Base folder.\n"),
            ],
            vault_root=served,
            post_commit_fanout=False,
            _validate_prepared_bindings=bindings,
        )

    before = tree(served)
    start = revision(served)
    with pytest.raises(RuntimeError):
        mixed_batch()
    assert tree(served) == before, "the files that the failed batch published must be restored"
    assert revision(served) == start
    assert not store_rows(served, "SELECT 1 FROM store_pages WHERE path = ?", GAMMA)

    failing[0] = False
    bindings_calls.clear()
    mixed_batch()
    assert (served / diagram).read_bytes() == payload
    assert (served / probe).exists()
    assert revision(served) > start
    assert bm25_paths(served, "harbour") == [GAMMA]


def test_a_write_with_no_service_refuses_and_a_read_does_not_need_one(stored):  # noqa: F811
    """A command line write that falls back to Markdown, because no thread holds the store."""
    with pytest.raises(OpError) as refused:
        runtime.route("create_note", stored, {}, write=True)
    assert refused.value.code == availability.SERVICE_REQUIRED
    assert runtime.route("find", stored, {}) is None


def test_a_batch_off_the_store_thread_refuses_and_changes_no_byte(stored):  # noqa: F811
    """A batch from a thread that does not hold the store, which would write Markdown it ignores."""
    before = tree(stored)
    with pytest.raises(OpError) as refused:
        vault_module.batch_atomic_write(
            [planned(stored, GAMMA, GAMMA_TEXT, create_only=True)], vault_root=stored
        )
    assert refused.value.code == availability.OFF_THREAD
    assert tree(stored) == before


@pytest.mark.parametrize(
    ("folder", "page", "refused"),
    [
        ("Knowledge Base/Notes", GAMMA, False),
        ("Outside", "Outside/Probe.md", True),
        ("Outside", GAMMA, True),
    ],
    ids=[
        "a folder that the store owns",
        "a folder that holds files on disk",
        "a folder that holds files on disk, with only a page in the batch",
    ],
)
def test_a_folder_census_binds_a_batch_only_where_the_batch_writes_on_disk(
    served, folder, page, refused
):
    """A census that stops binding a folder where files live on disk, or refuses a stored page."""
    (served / folder).mkdir(parents=True, exist_ok=True)
    census = vault_module.DirectoryCensusGuard.capture(served, folder, max_entries=100)
    (served / folder / "stray.txt").write_text("a file that appeared after the census\n")
    batch = [planned(served, page, GAMMA_TEXT, create_only=True)]
    if refused:
        with pytest.raises(vault_module.PathGuardError):
            vault_module.batch_atomic_write(
                batch, vault_root=served, required_guards=[census], post_commit_fanout=False
            )
        assert not (served / page).exists()
        with read.snapshot(served) as view:
            assert view.page(page) is None
    else:
        vault_module.batch_atomic_write(
            batch, vault_root=served, required_guards=[census], post_commit_fanout=False
        )
        with read.snapshot(served) as view:
            assert view.page(page) is not None


def test_a_fan_out_that_a_caller_runs_after_its_own_batch_refreshes_no_sidecar_in_store_mode(
    served, monkeypatch
):
    """File-mode rows written beside the store's, by a caller that fans out after its own batch."""
    refreshed = []
    monkeypatch.setattr(
        "evermatter.index_sync.upsert_after_write", lambda *arguments, **keywords: refreshed.append(1)
    )
    assert vault_module.post_commit_batch_fanout(served, [served / ALPHA], None, None) is True
    assert refreshed == []


def test_a_batch_that_mixes_a_page_a_binary_and_a_file_the_store_does_not_own(served):
    """A mixed batch that loses a part: a binary that is not durable, or a file with no rows."""
    payload = bytes(range(64))
    diagram = "Knowledge Base/Notes/second.bin"
    content = vault_module.PreparedBinaryContent(
        io.BytesIO(payload), len(payload), hashlib.sha256(payload).hexdigest()
    )
    vault_module.batch_atomic_write(
        [
            planned(served, GAMMA, GAMMA_TEXT, create_only=True),
            vault_module.PlannedWrite(
                served / diagram,
                content,
                create_only=True,
                expected_hash=vault_module.MISSING_CONTENT_HASH,
            ),
            planned(served, OUTSIDE, "# Loose\n\nA page outside the Knowledge Base folder.\n"),
        ],
        vault_root=served,
        post_commit_fanout=False,
    )
    assert (served / diagram).read_bytes() == payload
    assert not (served / GAMMA).exists()
    assert (served / OUTSIDE).exists()
    with read.snapshot(served) as view:
        assert view.binary(diagram).sha256 == hashlib.sha256(payload).hexdigest()
        assert view.page(GAMMA) is not None
        assert view.page(OUTSIDE) is None
    assert store_rows(served, "SELECT 1 FROM pages WHERE path = ?", OUTSIDE)
    assert bm25_paths(served, "harbour") == [GAMMA]


def test_a_batch_of_files_the_store_does_not_hold_commits_through_the_file_writer(served):
    """A curation run's JSON file is no page, binary or Markdown file, so the store has no change
    for it and refuses an empty one: every curation run failed to seal in a store-mode vault."""
    run_file = "Knowledge Base/_Governance/curation/runs/run-1/plan.json"
    vault_module.batch_atomic_write(
        [planned(served, run_file, '{"version": 1}\n', create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    assert (served / run_file).read_text() == '{"version": 1}\n'
    assert not store_rows(served, "SELECT 1 FROM store_pages WHERE path = ?", run_file)


def apply_curation_run(root, proposed):
    """Approve a sealed run and call again until it is no longer executing."""
    result = commands.op_maintain_memory(
        root,
        mode="curation",
        curation_action="apply",
        run_id=proposed["run_id"],
        plan_id=proposed["plan_id"],
        expected_plan_fingerprint=proposed["plan_fingerprint"],
        why="Approved in the test.",
    )
    while result["phase"] == "executing":
        result = commands.op_maintain_memory(
            root,
            mode="curation",
            curation_action="resume",
            run_id=proposed["run_id"],
            plan_id=proposed["plan_id"],
        )
    return result


def test_a_curation_plan_seals_and_completes_in_a_store_mode_vault(served):
    """Every sealing write of a run failed in store mode, so no plan could be proposed."""
    plan = {
        "version": 1,
        "title": "A plain note",
        "steps": [
            {
                "step_id": "note",
                "kind": "create-note",
                "args": {
                    "title": "Plain note",
                    "slug": "plain-note",
                    "content": "## Observations\n\n- [finding] A plain note. ^plain\n",
                    "relation_disposition": "reviewed_none",
                    "relation_review_reason": "No honest relation exists for this fixture.",
                },
            }
        ],
    }
    proposed = commands.op_maintain_memory(
        served, mode="curation", curation_action="propose", plan=plan
    )
    done = apply_curation_run(served, proposed)
    assert done["phase"] == "completed"
    with read.snapshot(served) as view:
        assert view.page(done["step"]["path"]) is not None


def test_a_relocation_of_two_pages_seals_and_completes_in_a_store_mode_vault(served):
    proposed = commands.op_maintain_memory(
        served,
        mode="curation",
        curation_action="relocate",
        pages=[ALPHA, BETA],
        to_project="meadow",
    )
    assert proposed["sealed"] is True
    assert apply_curation_run(served, proposed)["phase"] == "completed"
    with read.snapshot(served) as view:
        for rel in (ALPHA, BETA):
            assert "project: meadow" in view.page(rel).body.decode()


MOVED = {
    ALPHA: "Knowledge Base/Notes/Alpha Moved.md",
    BETA: "Knowledge Base/Notes/Beta Moved.md",
}


def propose_moves(root, *pages):
    """A sealed run that moves each page to its new path."""
    plan = {
        "version": 1,
        "title": "Rename pages",
        "steps": [
            {
                "step_id": f"move-{number:04d}",
                "kind": "move",
                "args": {"old_path": page, "new_path": MOVED[page]},
            }
            for number, page in enumerate(pages, 1)
        ],
    }
    return commands.op_maintain_memory(root, mode="curation", curation_action="propose", plan=plan)


def curation_status(root, proposed):
    return commands.op_maintain_memory(
        root, mode="curation", curation_action="status", run_id=proposed["run_id"]
    )


def block_on_a_move_that_committed_without_its_witness(root, monkeypatch, *pages):
    """The state that every store-mode move once left: the page moved, its witness never committed."""
    proposed = propose_moves(root, *pages)
    with monkeypatch.context() as patch:
        patch.setattr(curation_witness, "augment_batch", lambda writes, **_: (writes, None))
        with pytest.raises(CurationError) as blocked:
            apply_curation_run(root, proposed)
    assert blocked.value.code == "CURATION_OUTCOME_UNCERTAIN"
    with read.snapshot(root) as view:
        assert view.page(pages[0]) is None and view.page(MOVED[pages[0]]) is not None
    return proposed


def test_a_curation_move_that_changes_a_pages_path_completes_in_a_store_mode_vault(served):
    """A store-mode move lands its page in the store transaction, not as a planned write, so its
    witness never committed with it: the page moved and the run blocked as uncertain."""
    proposed = propose_moves(served, ALPHA)

    done = apply_curation_run(served, proposed)

    assert done["phase"] == "completed"
    with read.snapshot(served) as view:
        assert view.page(ALPHA) is None and view.page(MOVED[ALPHA]) is not None
    receipts = curation_status(served, proposed)["receipts"]
    assert [(r["step_id"], r["outcome"]) for r in receipts] == [("move-0001", "committed")]


def test_an_undo_of_a_store_mode_move_moves_the_page_back(served):
    """The inverse move lands its page in the store transaction too, so its witness needs the same
    landed bytes: an undo that blocked would leave the page at its new path with no way back."""
    proposed = propose_moves(served, ALPHA)
    assert apply_curation_run(served, proposed)["phase"] == "completed"
    before = {"run_id": proposed["run_id"]}

    undo = commands.op_maintain_memory(
        served, mode="curation", curation_action="propose-compensation", **before
    )
    result = commands.op_maintain_memory(
        served, mode="curation", curation_action="apply-compensation", **before,
        plan_id=undo["plan_id"], expected_plan_fingerprint=undo["plan_fingerprint"],
        why="Undone in the test.",
    )
    while result["phase"] == "executing":
        result = commands.op_maintain_memory(
            served, mode="curation", curation_action="resume", **before, plan_id=undo["plan_id"]
        )

    assert result["phase"] == "compensated"
    with read.snapshot(served) as view:
        assert view.page(ALPHA) is not None and view.page(MOVED[ALPHA]) is None


def test_a_run_blocked_by_a_move_that_committed_without_its_witness_finishes_on_resume(
    served, monkeypatch
):
    """A run that the missing witness blocked: resume stopped on a stale binding and wrote a failed
    receipt for a move that had committed, and status offered that resume."""
    proposed = block_on_a_move_that_committed_without_its_witness(
        served, monkeypatch, ALPHA, BETA
    )
    assert curation_status(served, proposed)["next_action"] == "resume"

    done = commands.op_maintain_memory(
        served, mode="curation", curation_action="resume",
        run_id=proposed["run_id"], plan_id=proposed["plan_id"],
    )
    while done["phase"] == "executing":
        done = commands.op_maintain_memory(
            served, mode="curation", curation_action="resume",
            run_id=proposed["run_id"], plan_id=proposed["plan_id"],
        )

    assert done["phase"] == "completed"
    with read.snapshot(served) as view:
        for page in (ALPHA, BETA):
            assert view.page(page) is None and view.page(MOVED[page]) is not None
    receipts = curation_status(served, proposed)["receipts"]
    assert [(r["step_id"], r["outcome"], r["effect"].get("reconciled")) for r in receipts] == [
        ("move-0001", "recovered-committed", "postcondition"),
        ("move-0002", "committed", None),
    ]


def test_a_blocked_move_whose_page_never_moved_is_retried_by_the_resume(served, monkeypatch):
    """Failure caught: every move step blocked as uncertain with no rename intent was reconciled as
    a move that had landed, so a step that stopped before its page moved failed for good on resume
    and status offered none, where it once retried the step and completed the run."""
    proposed = propose_moves(served, ALPHA)
    with monkeypatch.context() as patch:
        def stop_uncertain(*_arguments, **_keywords):
            raise CurationError("CURATION_OUTCOME_UNCERTAIN", "the leaf stopped before it moved the page")

        patch.setattr(curation, "_dispatch_step", stop_uncertain)
        with pytest.raises(CurationError):
            apply_curation_run(served, proposed)
    blocked = curation_status(served, proposed)
    assert blocked["phase"] == "blocked" and blocked["next_action"] == "resume"

    done = commands.op_maintain_memory(
        served, mode="curation", curation_action="resume",
        run_id=proposed["run_id"], plan_id=proposed["plan_id"],
    )
    while done["phase"] == "executing":
        done = commands.op_maintain_memory(
            served, mode="curation", curation_action="resume",
            run_id=proposed["run_id"], plan_id=proposed["plan_id"],
        )

    assert done["phase"] == "completed"
    with read.snapshot(served) as view:
        assert view.page(ALPHA) is None and view.page(MOVED[ALPHA]) is not None
    receipts = curation_status(served, proposed)["receipts"]
    assert [(r["outcome"], r["effect"].get("reconciled")) for r in receipts] == [("committed", None)]


def test_a_blocked_move_whose_page_changed_after_it_moved_stays_blocked_with_no_receipt(
    served, writer, monkeypatch  # noqa: F811
):
    """Reconciling a move that its page's later edit changed would record a step that the vault does
    not show: it stays blocked and says what differs."""
    proposed = block_on_a_move_that_committed_without_its_witness(served, monkeypatch, ALPHA)
    edit = write.PagePut(MOVED[ALPHA], b"---\ntitle: Alpha\n---\n# Alpha\n\nEdited after the move.\n")
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", puts=(edit,)))

    status = curation_status(served, proposed)
    assert status["next_action"] is None
    assert MOVED[ALPHA] in status["needs_inspection"]
    with pytest.raises(CurationError) as refused:
        commands.op_maintain_memory(
            served, mode="curation", curation_action="resume",
            run_id=proposed["run_id"], plan_id=proposed["plan_id"],
        )

    assert refused.value.code == "CURATION_OUTCOME_UNCERTAIN"
    assert MOVED[ALPHA] in refused.value.reason
    after = curation_status(served, proposed)
    assert after["phase"] == "blocked" and after["receipts"] == []


def test_a_binary_delete_that_the_disk_already_made_queues_no_removal(stored, writer):  # noqa: F811
    """A delete of a binary's record that also queues the removal of a file that is already gone,
    so that a file restored before the projector runs is taken away."""
    found = "Knowledge Base/Notes/found.bin"
    digest = hashlib.sha256(DIAGRAM_BYTES).hexdigest()
    change = write.StoreChange(
        write.Origin.GOVERNED, "test", binaries=(write.BinaryRecord(found, digest, 256),)
    )
    write.commit(writer, change)

    def drop(rel, **how):
        gone = write.StoreChange(
            write.Origin.GOVERNED, "test", binary_deletes=(write.BinaryDelete(rel, **how),)
        )
        write.commit(writer, gone)
        return store_rows(
            stored, "SELECT operation FROM store_projection_queue WHERE path = ?", rel
        )

    assert drop(found, on_disk=True) == [], "the file is gone, so nothing is left to remove"
    assert drop(DIAGRAM) == [("delete",)], "a governed delete still queues the file's removal"
    assert not store_rows(
        stored, "SELECT path FROM store_binaries WHERE path IN (?, ?)", found, DIAGRAM
    )
    assert store_rows(
        stored, "SELECT operation FROM store_audit WHERE path = ? ORDER BY seq", found
    ) == [("write",), ("delete",)]


def test_a_change_to_a_binary_whose_move_is_queued_refuses_and_keeps_its_only_copy(
    stored, writer  # noqa: F811
):
    """A change that touches a binary's queued move before its file moved, and so splits the move
    into a write that no projector can make and a delete that removes the only copy of the bytes."""
    moved = "Knowledge Base/Notes/moved.bin"
    digest = hashlib.sha256(DIAGRAM_BYTES).hexdigest()
    move = write.BinaryMove(DIAGRAM, moved, digest, len(DIAGRAM_BYTES))
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", binary_moves=(move,)))

    with pytest.raises(write.StoreConflict):
        write.commit(
            writer,
            write.StoreChange(
                write.Origin.GOVERNED, "test", binary_deletes=(write.BinaryDelete(moved),)
            ),
        )

    queued = "SELECT operation, from_path FROM store_projection_queue WHERE path = ?"
    assert store_rows(stored, queued, moved) == [("move", DIAGRAM)]
    assert (stored / DIAGRAM).read_bytes() == DIAGRAM_BYTES


def test_a_folder_and_a_name_that_only_the_store_holds_are_taken_not_new(served):
    """A page named over a stored page whose file is not written, or a second folder spelling."""
    stored_only = "Knowledge Base/Stored Only/Gamma.md"
    vault_module.batch_atomic_write(
        [planned(served, stored_only, GAMMA_TEXT, create_only=True)],
        vault_root=served,
        post_commit_fanout=False,
    )
    assert not (served / "Knowledge Base/Stored Only").exists()
    folder = served / "Knowledge Base/Stored Only"
    assert vault_module.unique_path(folder, "Gamma", ".md", vault_root=served).name == "Gamma-2.md"
    assert (
        vault_module.respell_new_path(served, "Knowledge Base/stored only/Delta.md")
        == "Knowledge Base/Stored Only/Delta.md"
    )


@pytest.mark.skipif(sys.platform in {"win32", "darwin"}, reason="needs a case-sensitive volume")
def test_a_page_written_into_a_split_lands_in_the_fuller_stored_spelling(served):
    """Defect: the store walk accepts an exact folder and keeps filling the smaller side of a split."""
    for stem in ("Gamma", "Delta"):
        vault_module.batch_atomic_write(
            [planned(served, f"Knowledge Base/Notes/Stored Only/{stem}.md", GAMMA_TEXT, create_only=True)],
            vault_root=served,
            post_commit_fanout=False,
        )
    loose = served / "Knowledge Base/Notes/stored only"
    loose.mkdir(parents=True)
    (loose / "chart.png").write_bytes(b"png")

    assert (
        vault_module.respell_new_path(served, "Knowledge Base/Notes/stored only/notes/Epsilon.md")
        == "Knowledge Base/Notes/Stored Only/notes/Epsilon.md"
    )


@pytest.mark.skipif(sys.platform in {"win32", "darwin"}, reason="needs a case-sensitive volume")
def test_a_stored_split_is_merged_into_its_canonical_spelling(served, writer):  # noqa: F811
    """Defect: the merge reads only the disk and misses pages that only the store holds."""
    from evermatter import path_variants

    for stem in ("Gamma", "Delta"):
        vault_module.batch_atomic_write(
            [planned(served, f"Knowledge Base/Notes/Stored Only/{stem}.md", GAMMA_TEXT, create_only=True)],
            vault_root=served,
            post_commit_fanout=False,
        )
    # A governed write refuses a second spelling, so the split arrives as an outside edit leaves it.
    write.commit(
        writer,
        write.StoreChange(
            write.Origin.OUTSIDE_EDITOR,
            "an outside edit that splits a folder",
            puts=(write.PagePut("Knowledge Base/Notes/stored only/Epsilon.md", GAMMA_TEXT.encode()),),
        ),
    )

    preview = path_variants.preview(served)
    assert [unit["from"] for unit in preview["moves"]] == ["Knowledge Base/Notes/stored only/Epsilon.md"]
    result = path_variants.apply(served, plan_id=preview["plan_id"], why="merge the stored split")

    assert result["moved"] == [
        {"from": "Knowledge Base/Notes/stored only/Epsilon.md", "to": "Knowledge Base/Notes/Stored Only/Epsilon.md"}
    ]
    rows = store_rows(served, "SELECT path FROM store_pages WHERE path LIKE ?", "Knowledge Base/Notes/%Epsilon.md")
    assert rows == [("Knowledge Base/Notes/Stored Only/Epsilon.md",)]


def _store_pages(root, folder, stems):
    for stem in stems:
        vault_module.batch_atomic_write(
            [planned(root, f"{folder}/{stem}.md", GAMMA_TEXT, create_only=True)],
            vault_root=root,
            post_commit_fanout=False,
        )


def test_a_folder_that_only_the_store_holds_takes_a_write_that_differs_by_a_separator(served):
    """Defect: the store walk steers only the case, so `stored only/` opens beside the stored `Stored-Only/`."""
    _store_pages(served, "Knowledge Base/Notes/Stored-Only", ["Gamma"])
    assert not (served / "Knowledge Base/Notes/Stored-Only").exists()

    assert (
        vault_module.respell_new_path(served, "Knowledge Base/Notes/stored only/Delta.md")
        == "Knowledge Base/Notes/Stored-Only/Delta.md"
    )


def test_a_folder_leaf_that_only_the_store_holds_is_steered_when_the_caller_names_a_folder(served):
    """Defect: a leaf folder is judged by the disk alone, so a stored `Stored-Only` is invisible to its own look-alike."""
    _store_pages(served, "Knowledge Base/Notes/Stored-Only", ["Gamma"])
    assert not (served / "Knowledge Base/Notes/Stored-Only").exists()

    assert (
        vault_module.respell_new_path(served, "Knowledge Base/Notes/stored only", leaf_is_folder=True)
        == "Knowledge Base/Notes/Stored-Only"
    )


def test_a_stored_group_never_gains_a_third_spelling(served):
    """Defect: the store walk takes the first look-alike by name, so the smaller stored side keeps growing."""
    _store_pages(served, "Knowledge Base/Notes/stored_only", ["Gamma", "Delta", "Epsilon"])
    _store_pages(served, "Knowledge Base/Notes/Stored-Only", ["Zeta"])

    assert (
        vault_module.respell_new_path(served, "Knowledge Base/Notes/storedonly/Eta.md")
        == "Knowledge Base/Notes/stored_only/Eta.md"
    )


def test_a_stored_separator_pair_is_merged_into_its_canonical_spelling(served):
    """Defect: the merge groups stored folders by case only, so a stored pair that differs by a hyphen stays two."""
    from evermatter import path_variants

    _store_pages(served, "Knowledge Base/Notes/Stored-Only", ["Gamma", "Delta"])
    _store_pages(served, "Knowledge Base/Notes/stored only", ["Epsilon"])

    preview = path_variants.preview(served)
    assert [unit["from"] for unit in preview["moves"]] == ["Knowledge Base/Notes/stored only/Epsilon.md"]
    result = path_variants.apply(served, plan_id=preview["plan_id"], why="merge the stored pair")

    assert result["moved"] == [
        {"from": "Knowledge Base/Notes/stored only/Epsilon.md", "to": "Knowledge Base/Notes/Stored-Only/Epsilon.md"}
    ]
    rows = store_rows(served, "SELECT path FROM store_pages WHERE path LIKE ?", "Knowledge Base/Notes/%Epsilon.md")
    assert rows == [("Knowledge Base/Notes/Stored-Only/Epsilon.md",)]


def test_the_rows_that_governed_commands_commit_equal_a_cold_derivation_from_the_files(
    served, tmp_path
):
    """Rows that a commit derives from its own bytes and that differ from a cold derivation:
    a link that resolves to another page, a stale title, a missing identity."""
    first = commands.op_remember(
        served,
        title="Heron survey",
        status="draft",
        content="## Observations\n\n- [finding] Herons nest beside [[Alpha]].\n",
        summary="A survey finding for the test rig.",
    )["path"]
    commands.op_remember(
        served,
        title="Wader census",
        status="draft",
        content="## Observations\n\n- [finding] Waders follow the [[Heron survey]].\n",
        summary="A census finding for the test rig.",
    )
    # The edit commands read a page from disk, which the readers' task changes: edit by batch.
    with read.snapshot(served) as view:
        body = view.page(first).body.decode()
    vault_module.batch_atomic_write(
        [planned(served, first, body.replace("nest beside", "nest near"), expected_hash=sha(body))],
        vault_root=served,
        post_commit_fanout=False,
    )
    # The projector's step, run by hand: each stored page becomes its file, with its stored mtime.
    with read.snapshot(served) as view:
        for meta in view.pages():
            target = projection.write_file(
                served, meta.path, view.page(meta.path).body, durable=False
            )
            os.utime(target, ns=(meta.mtime_ns, meta.mtime_ns))
    expected = tmp_path / "expected.sqlite"
    verify.derive_expected(served, expected)
    with closing(sqlite3.connect(connection.store_path(served))) as store:
        comparison = verify.compare_tables(store, expected)
    assert comparison.tables, "the comparison must cover tables for this check to mean anything"
    assert comparison.differences == ()


def test_under_a_class_policy_a_plain_edit_cannot_drop_an_own_class_without_the_owner(served, writer, monkeypatch):  # noqa: F811
    """A permitted writer declassifying a stored page through an ordinary edit instead of classify."""
    from test_governance_egress import SCOPE_ID

    from evermatter.governance import policy, sensitivity_writes

    classified = "---\ntype: note\nsensitivity: [health]\n---\n# Gamma\n\nA lab result.\n"
    vault_module.batch_atomic_write([planned(served, GAMMA, classified)], vault_root=served, post_commit_fanout=False)
    rule = f"governance_version: 1\nid: {SCOPE_ID}\nsensitivity: [health]\n"
    compiled = policy.compile_documents({"scopes/health.yaml": rule.encode()})
    monkeypatch.setattr(policy, "load", lambda _root: compiled)
    # A writer who may edit the page but is not the unrestricted owner.
    monkeypatch.setattr(sensitivity_writes, "unrestricted_owner", lambda _root: False)

    with pytest.raises(ValueError, match="SENSITIVITY_OWNER_REQUIRED"):
        vault_module.batch_atomic_write(
            [planned(served, GAMMA, classified.replace("sensitivity: [health]\n", ""))],
            vault_root=served, post_commit_fanout=False,
        )
    assert store_rows(served, "SELECT body FROM store_pages WHERE path = ?", GAMMA) == [(classified.encode(),)]

    kept = classified.replace("A lab result.", "A later lab result.")
    vault_module.batch_atomic_write([planned(served, GAMMA, kept)], vault_root=served, post_commit_fanout=False)
    assert store_rows(served, "SELECT body FROM store_pages WHERE path = ?", GAMMA) == [(kept.encode(),)]


def test_a_record_names_its_sources_through_the_command_and_keeps_their_class(served, writer):  # noqa: F811
    """A `sources` argument that the tool layer accepts and then drops, so the row never inherits a class."""
    from test_collection_store_writer import CID, manifest_path, manifest_text

    from evermatter.governance.principal import library_scope

    cid = "3f9e1d2c-7b6a-4e5d-8c4b-2a1f0e9d8c7b"
    source = "Knowledge Base/Sources/Lab.md"
    raw = "---\ntype: source\nexomem_id: 0c3a6e8f-1b2d-4c5e-9f7a-6b8c0d2e4f61\nsensitivity: [health]\n---\n# Lab\n"
    with library_scope():
        vault_module.batch_atomic_write([planned(served, source, raw)], vault_root=served, post_commit_fanout=False)
        writer.create_collection(manifest_path().replace("/Work/", "/Labs/"),
                                 manifest_text().replace("Work", "Labs").replace(CID, cid),
                                 why="create records", scaffold=False)
        added = commands.op_record_memory(served, action="append", collection=cid, item={"title": "Panel"},
                                          why="log the panel", sources=[source])

    assert added["outcome"] == "committed", added
    assert store_rows(served, "SELECT classes FROM row_sensitivity_floor") == [('["health"]',)]


def test_a_note_citing_a_classified_source_carries_and_then_inherits_its_classes(served, writer):  # noqa: F811
    """The batch path adds a cited Source's classes to the note's floor and binds the citation, so a later
    class on the Source reaches the note without rewriting it."""
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import page_lifetimes, page_sensitivity

    source, note_path = "Knowledge Base/Sources/Lab.md", "Knowledge Base/Notes/Lab summary.md"
    with library_scope():
        vault_module.batch_atomic_write(
            [planned(served, source, "---\ntype: source\nsensitivity: [health]\n---\n# Lab\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
        vault_module.batch_atomic_write(
            [planned(served, note_path, "---\ntype: note\nsources: ['[[Lab]]']\n---\n# Lab summary\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)

    def stored_note():
        with read.request_snapshot(served), read.snapshot(served) as view:
            body = view.page(note_path).body.decode()
            identity = page_lifetimes.by_path(view.connection, [note_path])[note_path].identity
            proof = page_sensitivity.current(view.connection, [(note_path, identity)]).get((note_path, identity))
        return body, None if proof is None else proof.classes.effective

    body, effective = stored_note()
    assert "inherited_sensitivity: [health]" in body or "inherited_sensitivity:\n- health" in body, body
    assert effective == frozenset({"health"})

    from evermatter.vault_store import lineage_carry

    with library_scope():
        # A raise that outruns the staging budget answers with the retry error; a caller retries after the
        # store thread drains, and the retry resumes the sealed preparation.
        for _ in range(50):
            try:
                classified = commands.op_classify_page(served, path=source, sensitivity=["health", "financial"],
                                                       reason="add the billing class")
                break
            except lineage_carry.LineagePending:
                derivation.drain(served, writer)
        else:
            raise AssertionError("the class raise never sealed its lineage preparation")
        assert classified.get("outcome", "committed") != "refused", classified
        derivation.drain(served, writer)
    after, effective = stored_note()
    assert after == body
    assert effective == frozenset({"health", "financial"})

    # Deleting the Source does not declassify what was derived from it.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove the source",
                                           deletes=(write.PageDelete(source),)))
    edited = body.replace("type: note\n", "type: note\nsensitivity: [identity]\n", 1)
    with library_scope():
        derivation.drain(served, writer)
        # The note derives again with the Source gone; it keeps what the Source held when it left.
        vault_module.batch_atomic_write([planned(served, note_path, edited)], vault_root=served,
                                        post_commit_fanout=False)
        derivation.drain(served, writer)
    assert stored_note()[1] == frozenset({"health", "financial", "identity"})


def test_a_rename_that_repairs_its_citers_links_keeps_them_bound(served, writer):  # noqa: F811
    """The link repair re-keys the binding instead of dropping it, so a later class still reaches the citer."""
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import page_lifetimes, page_sensitivity

    cited, renamed = "Knowledge Base/Notes/Assay.md", "Knowledge Base/Notes/Assay results.md"
    citer = "Knowledge Base/Notes/Assay summary.md"
    with library_scope():
        vault_module.batch_atomic_write(
            [planned(served, cited, "---\ntype: note\nsensitivity: [health]\n---\n# Assay\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
        vault_module.batch_atomic_write(
            [planned(served, citer, "---\ntype: note\nsources: ['[[Assay]]']\n---\n# Assay summary\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
        moved = commands.op_move_file(served, cited, renamed)
        assert moved.get("outcome", "committed") != "refused", moved
        derivation.drain(served, writer)

    def citer_state():
        with read.request_snapshot(served), read.snapshot(served) as view:
            body = view.page(citer).body.decode()
            identity = page_lifetimes.by_path(view.connection, [citer])[citer].identity
            proof = page_sensitivity.current(view.connection, [(citer, identity)]).get((citer, identity))
        return body, None if proof is None else proof.classes.effective

    body, effective = citer_state()
    assert "[[Assay results]]" in body and effective == frozenset({"health"}), body
    with library_scope():
        classified = commands.op_classify_page(served, path=renamed, sensitivity=["health", "financial"],
                                               reason="add the billing class")
        assert classified.get("outcome", "committed") != "refused", classified
        derivation.drain(served, writer)
    assert citer_state()[1] == frozenset({"health", "financial"})


def test_a_class_on_a_page_the_graph_does_not_index_is_refused(served, writer):  # noqa: F811
    """No dependent could inherit it, so the write says where to save the page instead."""
    import pytest

    from evermatter.governance.principal import library_scope

    outside = "Knowledge Base/_trash/Loose.md"
    with library_scope(), pytest.raises(Exception, match="SENSITIVITY_PAGE_UNTRACKED"):
        vault_module.batch_atomic_write(
            [planned(served, outside, "---\ntype: note\nsensitivity: [health]\n---\n# Loose\n")],
            vault_root=served, post_commit_fanout=False)
    with read.request_snapshot(served), read.snapshot(served) as view:
        assert view.page(outside) is None

    # A page classified before the rule, as an older writer left it: the release check names it.
    from evermatter import doctor

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "older writer", lineage_planned=True, puts=(
        write.PagePut(outside, b"---\ntype: note\nsensitivity: [health]\n---\n# Loose\n"),)))
    check = doctor._check_sensitivity_lineage(served)
    assert check.status == "warn" and check.details["untracked_paths"] == [outside], check


def test_a_source_recovered_from_the_trash_passes_its_live_classes_on_again(served, writer):  # noqa: F811
    """While trashed, the Source's tombstone keeps its classes on the note; once back, the live page does."""
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import page_lifetimes, page_sensitivity

    source, trashed = "Knowledge Base/Sources/Panel.md", "Knowledge Base/_trash/Panel.md"
    note_path = "Knowledge Base/Notes/Panel summary.md"
    with library_scope():
        vault_module.batch_atomic_write(
            [planned(served, source, "---\ntype: source\nsensitivity: [health]\n---\n# Panel\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
        vault_module.batch_atomic_write(
            [planned(served, note_path, "---\ntype: note\nsources: ['[[Panel]]']\n---\n# Panel summary\n")],
            vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)

    def state():
        with read.request_snapshot(served), read.snapshot(served) as view:
            identity = page_lifetimes.by_path(view.connection, [note_path])[note_path].identity
            proof = page_sensitivity.current(view.connection, [(note_path, identity)]).get((note_path, identity))
            tombstones = view.connection.execute("SELECT COUNT(*) FROM page_sensitivity_tombstones").fetchone()[0]
        return (None if proof is None else proof.classes.effective), tombstones

    with library_scope():
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "trash", moves=(write.PageMove(source, trashed),)))
        derivation.drain(served, writer)
    assert state() == (frozenset({"health"}), 1)

    with library_scope():
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "recover", moves=(write.PageMove(trashed, source),)))
        derivation.drain(served, writer)
    assert state() == (frozenset({"health"}), 0)

    with library_scope():
        classified = commands.op_classify_page(served, path=source, sensitivity=["health", "financial"],
                                               reason="add the billing class")
        assert classified.get("outcome", "committed") != "refused", classified
        derivation.drain(served, writer)
    assert state() == (frozenset({"health", "financial"}), 0)


def test_a_note_bound_to_a_deleted_unresolved_source_resolves_once_its_claim_is_dropped(served, writer):  # noqa: F811
    """An unresolved tombstone withholds its dependents, and an authored write that drops the claim frees them."""
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import page_lifetimes, page_sensitivity

    source, note_path = "Knowledge Base/Sources/Scan.md", "Knowledge Base/Notes/Scan summary.md"
    cited = "---\ntype: note\nsources: ['[[Scan]]']\n---\n# Scan summary\n"
    # A legacy Source: its claim predates bindings, so its own classes are unresolved.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "legacy", lineage_planned=True, puts=(
        write.PagePut(source, b"---\ntype: source\nsensitivity: [health]\nsources: ['[[Elsewhere]]']\n---\n# Scan\n"),)))
    with library_scope():
        derivation.drain(served, writer)
        vault_module.batch_atomic_write([planned(served, note_path, cited)], vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
    from evermatter import doctor

    # The release check names the legacy Source, which a class policy withholds until the owner re-saves it.
    assert source in doctor._check_sensitivity_lineage(served).details["unresolved_paths"]
    # Deleting the unresolved Source leaves an unresolved tombstone.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "remove", deletes=(write.PageDelete(source),)))

    def effective():
        with read.request_snapshot(served), read.snapshot(served) as view:
            body = view.page(note_path).body.decode()
            identity = page_lifetimes.by_path(view.connection, [note_path])[note_path].identity
            proof = page_sensitivity.current(view.connection, [(note_path, identity)]).get((note_path, identity))
        return body, None if proof is None else proof.classes.effective

    with library_scope():
        derivation.drain(served, writer)
        body, _ = effective()
        kept = body.replace("type: note\n", "type: note\nsensitivity: [identity]\n", 1)
        vault_module.batch_atomic_write([planned(served, note_path, kept)], vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
        assert effective()[1] is None  # still bound to the unknown: withheld
        dropped = kept.replace("sources: ['[[Scan]]']\n", "")
        vault_module.batch_atomic_write([planned(served, note_path, dropped)], vault_root=served,
                                        post_commit_fanout=False)
        derivation.drain(served, writer)
    assert effective()[1] == frozenset({"health", "identity"})


def test_a_note_created_through_the_file_door_inherits_the_class_of_the_source_it_cites(served, writer):  # noqa: F811
    """Defect: the create door hands the lineage plan a cached page state, whose frontmatter lists are tuples,
    and the plan read only lists, so the note bound no claim and inherited nothing from the Source it cited."""
    from evermatter import writer_lease
    from evermatter.governance.principal import library_scope
    from evermatter.vault_store import page_lifetimes, page_sensitivity

    source, note_path = "Knowledge Base/Sources/Panel.md", "Knowledge Base/Notes/Panel summary.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "source", puts=(
        write.PagePut(source, b"---\ntype: source\nsensitivity: [health]\n---\n# Panel\n"),)))
    with library_scope():
        derivation.drain(served, writer)
        writer_lease.invoke_command(
            next(command for command in commands.PRODUCT_COMMANDS if command.name == "manage_memory_file"),
            served, operation="create", path=note_path,
            content="---\ntype: note\nsources: ['[[Panel]]']\n---\n# Panel summary\n\nA reading.\n")
        derivation.drain(served, writer)
    with read.request_snapshot(served), read.snapshot(served) as view:
        identity = page_lifetimes.by_path(view.connection, [note_path])[note_path].identity
        proof = page_sensitivity.current(view.connection, [(note_path, identity)]).get((note_path, identity))

    assert proof is not None and "health" in proof.classes.effective, proof


def test_the_release_check_lists_a_page_waiting_for_its_classes_and_a_re_save_clears_it(served, writer):  # noqa: F811
    from evermatter import doctor
    from evermatter.governance.principal import library_scope

    page = "Knowledge Base/Notes/Waiting.md"
    with library_scope():
        vault_module.batch_atomic_write([planned(served, page, "---\ntype: note\n---\n# Waiting\n")],
                                        vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
    # A writer that skipped the lineage plan changed a class: its proof cannot be carried forward.
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "unplanned", lineage_planned=True, puts=(
        write.PagePut(page, b"---\ntype: note\nsensitivity: [health]\n---\n# Waiting\n"),)))
    with library_scope():
        derivation.drain(served, writer)
    check = doctor._check_sensitivity_lineage(served)
    assert check.status == "warn" and check.details["stale_paths"] == [page], check

    with library_scope():
        with read.request_snapshot(served), read.snapshot(served) as view:
            body = view.page(page).body.decode()
        vault_module.batch_atomic_write([planned(served, page, body)], vault_root=served, post_commit_fanout=False)
        derivation.drain(served, writer)
    assert doctor._check_sensitivity_lineage(served).details is None or page not in (
        doctor._check_sensitivity_lineage(served).details.get("stale_paths", []))


def test_a_file_capture_finds_its_duplicate_without_walking_the_vault(served, tmp_path, monkeypatch):
    """Each file of a batch commits under the mutation guard; a whole-catalogue reconcile there grows with the vault."""
    from evermatter import client_artifacts, lexstore, schema
    from evermatter.governance.principal import owner_principal, request_scope

    def walk(self):
        raise AssertionError("a store-mode capture reconciled the whole catalogue under the mutation guard")

    monkeypatch.setattr(lexstore.LexicalStore, "ensure_fresh", walk)

    def capture(*contents):
        staged = {}
        for index, content in enumerate(contents):
            path = tmp_path / f"staged-{index}"
            path.write_bytes(content)
            staged[index] = client_artifacts.StagedArtifact(
                "transfer", path, len(content), hashlib.sha256(content).hexdigest(), "text/plain", f"log-{index}.txt"
            )
        with request_scope(owner_principal()):
            return client_artifacts._commit_staged_sources(
                served, source_schema=schema.load_source_schema(served), title="Harbour log",
                staged=staged, outcomes=[None] * len(contents), source_fields={"source_type": "session"},
            )["files"]

    first, second = capture(b"tide at dawn\n", b"tide at dusk\n")
    assert [first["outcome"], second["outcome"]] == ["stored", "stored"]
    [again] = capture(b"tide at dawn\n")
    assert again["state"] == "already_stored" and again["ref"] == first["ref"]
