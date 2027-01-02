"""Store mode's importer: a change made outside Evermatter reaches the store, or is held, and no
person's bytes are lost.

OpenSpec make-vault-store-canonical tasks 4.2 and 4.3. The vault is the migration suite's
generated vault, moved into store mode by ``store-mode migrate``. The importer reads real files,
commits through the real ``write.commit`` on a real store writer, and the projector runs its real
passes. Each outcome is read back from the store's rows, never from the importer's own report.
"""

from __future__ import annotations

import hashlib
import itertools
import multiprocessing
import os
import queue
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import test_managed_collections_migration as managed_suite
import test_vault_store_migration as migration_suite
import test_vault_store_projector as projector_suite
from hard_kill import KILLED, kill_self
from test_vault_store_migration import ALPHA, BETA, DIAGRAM, DIAGRAM_BYTES, migrate_apply
from test_vault_store_projector import NOTES, commit, put, rows

from evermatter import (
    commands,
    extraction_parts,
    file_watcher,
    find,
    foreground_priority,
    held_operation,
    lexstore,
    recall_policy,
    server_runtime,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection, preview
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.kbdir import managed_root
from evermatter.vault import walk_vault_md
from evermatter.vault_store import (
    derivation,
    held,
    importer,
    migrate,
    mode,
    ownership,
    projector,
    read,
    relationship_files,
    relationships,
    rollback,
    verify,
    write,
)

# The generated vault and the store fixtures are the sibling suites' own: pytest finds a fixture by
# its name in this module, and an alias keeps a test's argument from shadowing an import.
coordinator_url = managed_suite.coordinator_url
vault = migration_suite.vault
stored = projector_suite.stored
writer = projector_suite.writer
projecting = projector_suite.projecting

GENERATED = f"{NOTES}/Generated"
PERSON = b"A person edited this page in an outside editor.\n"
LATER = b"The same person saved this page again.\n"
STORE_BYTES = b"---\ntitle: Alpha\ntype: note\n---\n# Alpha\n\nBytes that only the store holds.\n"
UNOWNED = "Knowledge Base/Records/Work/_collection.md"


def sha(body):
    return hashlib.sha256(body).hexdigest()


def generated(number):
    return f"{GENERATED}/Page{number:02d}.md"


def generated_bytes(number):
    return (
        f"---\ntitle: Page {number}\ntype: note\n---\n# Page {number}\n\n"
        f"The lighthouse keeper logs entry {number} in the tide table.\n"
    ).encode()


@pytest.fixture
def importing(stored, writer):
    """An importer whose store work runs on this thread's writer, as the store thread runs it."""
    return importer.Importer(stored, run=lambda work: work(writer))


def revision(root):
    return read.current_revision(root)


def imports(root, rel=None):
    """The audit rows that record an import, each with the origin that the store wrote."""
    where, arguments = ("", ()) if rel is None else (" AND path = ?", (rel,))
    return rows(
        root,
        f"SELECT path, origin FROM store_audit WHERE operation = 'import'{where} ORDER BY seq",
        *arguments,
    )


@pytest.fixture
def related_pages(stored, writer, projecting):
    source = b"# Alpha\n\n- [rule] Check the tide. ^tide\n"
    target = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    commit(
        writer,
        puts=(write.PagePut(ALPHA, source), write.PagePut(BETA, target)),
        relationship_change=relationships.Change(
            actor="owner",
            identities=(
                relationships.UnitIdentity("tide-id", ALPHA, "tide"),
                relationships.UnitIdentity("lamp-id", BETA, "lamp"),
            ),
            added=(relationships.Relationship("link-id", "tide-id", "supports", "lamp-id"),),
        ),
    )
    assert projecting.run_pass().projected == 2
    return source, target


def test_an_outside_body_edit_with_an_intact_relations_block_is_imported(
    stored, projecting, importing, related_pages,
):
    source, _target = related_pages
    edited_page = source.replace(b"# Alpha", b"# Harbor")
    path = stored / ALPHA
    projected = path.read_bytes()
    assert relationship_files.strip_block(projected) == source
    edited_file = projected.replace(b"# Alpha", b"# Harbor")
    path.write_bytes(edited_file)

    importing.import_paths([ALPHA])

    assert imports(stored, ALPHA) == [(ALPHA, "outside editor")]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited_page,)]
    assert rows(stored, "SELECT sha256, canonical_sha256 FROM store_manifest WHERE path = ?", ALPHA) == [
        (sha(edited_file), sha(edited_page)),
    ]
    assert projecting.run_pass().projected == 1
    assert relationship_files.strip_block(path.read_bytes()) == edited_page
    assert rows(stored, "SELECT id FROM store_relationships WHERE retired_revision IS NULL") == [("link-id",)]
    assert not rows(stored, "SELECT path FROM store_held")


def test_an_import_between_a_projection_and_its_record_leaves_the_projection_unheld(
    stored, writer, projecting, importing, related_pages, monkeypatch,
):
    """An importer that holds a projection with a relations block as a person's edit when the file
    watcher's import reads it after the projector published it and before the projector recorded it,
    so that no later revision of the page reaches its file again."""
    source, _target = related_pages
    grown = source + b"\n- [finding] The tide turned early. ^early\n"
    commit(writer, **put(ALPHA, grown))
    record = projector.Projector._record_projected
    watched = []

    def import_before_the_record(self, page, *rest):
        if page.path == ALPHA and not watched:
            watched.append(importing.import_paths([ALPHA]))
        return record(self, page, *rest)

    monkeypatch.setattr(projector.Projector, "_record_projected", import_before_the_record)
    assert projecting.run_pass().projected == 1
    assert (watched[0].held, rows(stored, "SELECT path FROM store_held")) == ([], [])
    watch = grown + b"\n- [decision] Keep the evening watch. ^watch\n"
    commit(writer, **put(ALPHA, watch))

    assert projecting.run_pass().projected == 1

    projected = (stored / ALPHA).read_bytes()
    assert projected != watch and relationship_files.strip_block(projected) == watch
    assert not rows(stored, "SELECT path FROM store_held")


@pytest.mark.parametrize("block", ["an earlier block", "another page's block"])
def test_a_page_file_with_a_block_that_is_not_its_current_one_takes_the_current_block(
    stored, writer, projecting, importing, related_pages, monkeypatch, block,
):
    """An importer that counts any verifying relations block on the stored page as Evermatter's, also with nothing
    queued for the path: a restored earlier file, or a block pasted from another page, then stays on disk for good,
    and the store-mode rollback names it as a person's edit."""
    source, _target = related_pages
    earlier = (stored / ALPHA).read_bytes()
    commit(writer, relationship_change=relationships.Change(
        actor="owner", added=(relationships.Relationship("lamp-link", "lamp-id", "supports", "tide-id"),),
    ))
    assert not projecting.run_pass().deferred
    current, beta = (stored / ALPHA).read_bytes(), (stored / BETA).read_bytes()
    betas_block = beta[len(relationship_files.strip_block(beta)):]
    assert current != earlier and relationship_files.strip_block(source + betas_block) == source
    (stored / ALPHA).write_bytes(earlier if block == "an earlier block" else source + betas_block)
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)

    importing.import_paths([ALPHA])
    projecting.run_pass()
    with closing(connection.open_reader(connection.store_path(stored), governed=False)) as reader:
        found = rollback.inspect(stored, reader)

    assert (stored / ALPHA).read_bytes() == current
    assert (found.edited, rows(stored, "SELECT path FROM store_held")) == ([], [])


def test_an_outside_edit_in_a_variant_folder_gets_one_name_advice_item(
    stored, writer, projecting, importing, monkeypatch
):
    """A person's spelling imports unchanged, with one review item naming the registered spelling."""
    registered = f"{NOTES}/Research Food"
    variant = f"{NOTES}/Research food"
    existing = f"{registered}/Existing.md"
    created = f"{variant}/Outside.md"
    commit(writer, **put(existing, b"# Existing\n"))
    assert projecting.run_pass().projected == 1
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 60)
    person = b"# Outside\n\nA page saved in an editor.\n"
    (stored / created).parent.mkdir(parents=True)
    (stored / created).write_bytes(person)

    assert importing.import_paths([created]).deferred == [created]
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    assert importing.import_paths([created]).imported == [created]
    assert (stored / created).read_bytes() == person

    with request_scope(owner_principal(surface="mcp")):
        listed = commands.op_review_memory(stored, mode="attention", limit=50)
    advice = [item for item in listed["items"] if "outside_name_advice" in item.get("categories", ())]

    assert len(advice) == 1
    assert advice[0]["path"] == created
    assert any(
        registered in reason["detail"]
        for reason in advice[0]["reasons"]
        if reason["category"] == "outside_name_advice"
    )
    assert (stored / created).read_bytes() == person

    importing.import_paths([created])
    with request_scope(owner_principal(surface="mcp")):
        again = commands.op_review_memory(stored, mode="attention", limit=50)
    assert [
        item for item in again["items"] if "outside_name_advice" in item.get("categories", ())
    ] == advice


def meta_advice(root):
    return rows(root, "SELECT key, value FROM store_meta WHERE key LIKE 'outside-name-advice/v1/%' ORDER BY key")


def seed_advice(writer, rel, kind, suggested, term):
    key, value = importer.name_advice._entry(rel, kind, suggested, term=term)
    with writer.handle.transaction() as tx:
        tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    return key


def test_an_outside_rename_with_folder_advice_defers_until_the_bytes_settle(
    stored, writer, projecting, importing, monkeypatch
):
    """A rename updates the file's change time, so its advice waits for settled bytes, as a plain import does."""
    registered = f"{NOTES}/Research Food"
    variant = f"{NOTES}/Research food"
    existing = f"{registered}/Existing.md"
    commit(writer, **put(existing, b"# Existing\n"))
    assert projecting.run_pass().projected == 1
    moved = f"{variant}/Beta.md"
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 60)
    (stored / variant).mkdir(parents=True)
    (stored / BETA).rename(stored / moved)

    report = importing.import_paths([BETA, moved])

    assert sorted(report.deferred) == sorted([BETA, moved])
    assert report.moved == {}
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", BETA) != []
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", moved) == []
    assert meta_advice(stored) == []

    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    again = importing.import_paths([BETA, moved])

    assert again.moved == {moved: BETA}
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", moved) != []
    assert any(
        importer.name_advice.decode(value)["path"] == moved for _key, value in meta_advice(stored)
    )


def test_a_sweep_compacts_resolved_name_advice_and_keeps_unresolved_advice(
    stored, writer, projecting, importing, monkeypatch
):
    registered = f"{NOTES}/Research Food"
    variant = f"{NOTES}/Research food"
    existing = f"{registered}/Existing.md"
    created = f"{variant}/Outside.md"
    commit(writer, **put(existing, b"# Existing\n"))
    assert projecting.run_pass().projected == 1
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    (stored / created).parent.mkdir(parents=True)
    (stored / created).write_bytes(b"# Outside\n")
    assert importing.import_paths([created]).imported == [created]
    resolved_keys = {key for key, _value in meta_advice(stored)}
    assert resolved_keys
    unresolved_key = seed_advice(writer, ALPHA, "folder", registered, NOTES)
    (stored / created).rename(stored / registered / "Outside.md")

    importing.sweep()

    keys = {key for key, _value in meta_advice(stored)}
    assert not keys & resolved_keys
    assert unresolved_key in keys
    from evermatter import audit

    findings = audit._check_outside_name_advice(stored)
    assert [finding.path for finding in findings] == [ALPHA]


def test_a_bounded_sweep_reads_no_file_after_its_time(stored, importing, monkeypatch):
    """Prevents: a first request that waits while every large original in the vault is read."""
    with monkeypatch.context() as patched:
        patched.setattr(importing, "_observe", lambda *_args, **_kwargs: pytest.fail("a file was read"))
        patched.setattr(importing, "_sweep_unowned", lambda *_args: None)
        bounded = importing.sweep(upkeep=False, settle_until=time.monotonic())
    assert bounded.unjudged and set(bounded.unjudged.values()) == {importer.BOUNDARY_BUSY}
    assert not bounded.settled

    (stored / ALPHA).unlink()
    assert importing.sweep().settled, "the next sweep must read every file again and see the deletion"


def test_a_bounded_sweep_leaves_the_rest_of_many_changes_to_the_next_one(stored, importing):
    """Prevents: a first request that waits for minutes while a bulk copy of pages is taken in."""
    written = [f"{NOTES}/Copied{number}.md" for number in range(3)]
    for rel in written:
        (stored / rel).write_bytes(f"# {rel}\n".encode())

    bounded = importing.sweep(upkeep=False, settle_until=time.monotonic())
    assert not bounded.imported and {bounded.unjudged[rel] for rel in written} == {importer.BOUNDARY_BUSY}

    assert set(importing.sweep().imported) == set(written)


def test_a_sweep_compacts_at_most_sixty_four_resolved_name_advice_rows(stored, writer, importing):
    keys = [
        seed_advice(writer, f"{NOTES}/Gone{number:02d}.md", "folder", f"{NOTES}/Research Food", NOTES)
        for number in range(70)
    ]

    importing.sweep()
    left = {key for key, _value in meta_advice(stored)}
    assert len(set(keys) - left) == 64
    assert len(left) == 6

    importing.sweep()
    assert meta_advice(stored) == []


def test_vocabulary_advice_names_the_registered_spelling(tmp_path):
    body = b"---\ntitle: Trial\ntype: experiment\ndomain: fod\n---\n# Trial\n"

    advice = importer.name_advice.vocabulary_advice(
        tmp_path, "Knowledge Base/Notes/Trial.md", body
    )

    assert [importer.name_advice.decode(value)["suggested"] for _key, value in advice] == ["food"]


def test_an_ordinary_editor_list_uses_no_projection_witness(stored, importing):
    path = stored / ALPHA
    edited_page = path.read_bytes() + b"\n- Notes \xc2\xb7 refer to section two\n"
    path.write_bytes(edited_page)

    assert importing.import_paths([ALPHA]).imported == [ALPHA]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited_page,)]
    assert not rows(stored, "SELECT path FROM store_held")


@pytest.mark.parametrize(
    "seed", [True, False, None], ids=["the-first-sweep-after-a-start", "a-later-sweep", "an-import-of-events"]
)
def test_a_sweep_reads_no_file_while_a_request_runs(stored, importing, monkeypatch, seed):
    """Hashing every owned file is CPU-bound Python: unyielded, it slowed every request (GIL)."""
    path = stored / ALPHA
    edited_page = path.read_bytes() + b"\nA line written in an outside editor.\n"
    path.write_bytes(edited_page)
    first_read = []
    observe = importer.Importer._observe

    def stamping(filesystem, rel, report, **options):
        first_read.append(time.monotonic())
        return observe(filesystem, rel, report, **options)

    monkeypatch.setattr(importer.Importer, "_observe", staticmethod(stamping))
    running, request_ended = threading.Event(), []

    def request():
        with foreground_priority.foreground():
            running.set()
            time.sleep(0.5)
            request_ended.append(time.monotonic())

    beside = threading.Thread(target=request, daemon=True)
    beside.start()
    assert running.wait(timeout=5)

    # The sweep runs on this thread, which owns the test's store writer.
    watcher = file_watcher.FileWatcher(stored, importer=importing)
    if seed is None:
        watcher._pending_import = {ALPHA}  # as an outside editor's event names it
        watcher._import_pending()
    else:
        assert watcher._reconcile_once(seed=seed) is True
    beside.join(timeout=5)

    assert first_read and first_read[0] >= request_ended[0]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited_page,)]


def test_a_busy_boundary_in_the_sweeps_media_recovery_lets_the_pass_finish_its_follow_up(
    stored, importing, monkeypatch
):
    """A media step that raises when another job holds the vault boundary: the pass then reports a
    failed sweep and skips its import follow-up, the listing comparison, the census and binding
    recovery, although its imports committed."""
    from evermatter import media_bindings, media_processing

    edited_page = (stored / ALPHA).read_bytes() + b"\nA line written in an outside editor.\n"
    (stored / ALPHA).write_bytes(edited_page)
    recoveries, bindings = [], []

    def busy(root, **options):
        recoveries.append(root)
        raise OpError("MUTATION_BUSY", "another job holds the vault boundary", "Retry later.")

    real_bindings = media_bindings.recover

    def following(root, **options):
        bindings.append(root)
        return real_bindings(root, **options)

    monkeypatch.setattr(media_processing, "reconcile_all_media", busy)
    monkeypatch.setattr(media_bindings, "recover", following)
    watcher = file_watcher.FileWatcher(stored, importer=importing)
    watcher._seed_published.set()

    assert watcher._sweep_store() is True
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited_page,)]
    assert len(bindings) == 1, "the pass recovered the media bindings after its media step"

    assert watcher._sweep_store() is True
    assert len(recoveries) == 2, "a later pass runs the media recovery again"


def test_an_intact_relations_block_allows_an_authored_wikilink_to_its_target(
    stored, projecting, importing, related_pages,
):
    source, _target = related_pages
    path = stored / ALPHA
    projected = path.read_bytes()
    assert relationship_files.strip_block(projected) == source
    edited_page = source + f"\nSee [[{BETA}#lamp]].\n".encode()
    path.write_bytes(edited_page + projected[len(source):])

    assert importing.import_paths([ALPHA]).imported == [ALPHA]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited_page,)]
    assert projecting.run_pass().projected == 1
    assert relationship_files.strip_block(path.read_bytes()) == edited_page
    assert not rows(stored, "SELECT path FROM store_held")


def test_an_editor_burst_defers_a_page_with_a_referenced_unit(stored, writer, projecting, importing, monkeypatch):
    original = b"# Beta\n\n- [rule] Light the lamp. ^lamp\n"
    commit(writer, puts=(
        write.PagePut(ALPHA, b"# Alpha\n\n![[Beta#^lamp]]\n"),
        write.PagePut(BETA, original),
    ))
    assert projecting.run_pass().projected == 2

    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 60)
    (stored / BETA).write_bytes(original.replace(b" ^lamp", b""))
    midway = importing.import_paths([BETA])
    assert midway.deferred == [BETA] and not midway.imported and not midway.held
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", BETA) == [(original,)]

    final = original.replace(b"Light", b"Check")
    (stored / BETA).write_bytes(final)
    assert importing.import_paths([BETA]).deferred == [BETA]
    assert not imports(stored, BETA)

    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    assert importing.import_paths([BETA]).imported == [BETA]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", BETA) == [(final,)]
    assert imports(stored, BETA) == [(BETA, "outside editor")]


@pytest.mark.parametrize(
    ("edit_body", "sweep"),
    [(False, False), (False, True), (True, False)],
    ids=["block-only-event", "block-only-sweep", "block-and-body"],
)
def test_removing_the_managed_block_queues_its_recovery(
    stored, projecting, importing, related_pages, edit_body, sweep,
):
    source, _target = related_pages
    path = stored / ALPHA
    projected = path.read_bytes()
    assert projected != source
    [(page_revision,)] = rows(stored, "SELECT revision FROM store_pages WHERE path = ?", ALPHA)
    edited = source.replace(b"# Alpha", b"# Harbor") if edit_body else source
    path.write_bytes(edited)

    if sweep:
        importing.sweep()
    else:
        importing.import_paths([ALPHA])

    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited,)]
    if edit_body:
        assert imports(stored, ALPHA) == [(ALPHA, "outside editor")]
    else:
        assert rows(stored, "SELECT revision FROM store_pages WHERE path = ?", ALPHA) == [(page_revision,)]
        assert not imports(stored, ALPHA)
    assert path.read_bytes() == edited
    assert projecting.run_pass().projected == 1
    expected = projected.replace(b"# Alpha", b"# Harbor") if edit_body else projected
    assert path.read_bytes() == expected
    assert not rows(stored, "SELECT path FROM store_held")


def test_managed_block_recovery_preserves_a_later_outside_edit(
    stored, projecting, importing, related_pages,
):
    source, _target = related_pages
    path = stored / ALPHA
    path.write_bytes(source)
    importing.import_paths([ALPHA])
    later = source + b"\nA second outside save.\n"
    path.write_bytes(later)

    assert projecting.run_pass().held == 1
    assert path.read_bytes() == later
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(source,)]
    assert rows(stored, "SELECT kind, body FROM store_held WHERE path = ?", ALPHA) == [("edit", later)]


@pytest.mark.parametrize(
    "survives", ["all rows", "locator row", "bare locator", "one marker", "copy outside intact block"],
)
def test_damaged_projection_cannot_put_a_withheld_target_in_the_authored_page(
    stored, writer, projecting, importing, related_pages, survives,
):
    from test_vault_store_readers import EXTERNAL, restrict_external

    source, _target = related_pages
    restrict_external(stored, 'paths: ["Notes/Beta.md"]')
    path = stored / ALPHA
    projection = path.read_bytes()[len(source):].splitlines(keepends=True)
    locator = f"{BETA}#lamp".encode()
    sample = next(line for line in projection if locator in line)
    if survives == "all rows":
        surviving = b"".join(line for line in projection if not line.startswith(b"<!--"))
    elif survives == "locator row":
        surviving = sample
    elif survives == "bare locator":
        surviving = locator + b"\n"
    elif survives == "copy outside intact block":
        surviving = sample + b"".join(projection)
    else:
        surviving = b"".join(projection[:-1])
    authored = source + b"\nAn outside edit.\n"
    damaged = authored + surviving
    path.write_bytes(damaged)

    importing.import_paths([ALPHA])

    with request_scope(EXTERNAL):
        with pytest.raises(ValueError, match="NOT_FOUND"):
            commands.op_read_memory(stored, path=BETA)
        result = commands.op_read_memory(stored, path=ALPHA)
        assert locator.decode() not in result["body"]
        assert held.person_file_bytes(stored, ALPHA) is None
        assert held_operation.listing(stored)["items"] == []
    assert rows(stored, "SELECT body FROM store_held WHERE path = ?", ALPHA) == [(damaged,)]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(source,)]
    with library_scope():
        [item] = held.list_held(stored)
        with pytest.raises(OpError, match="managed relations block"):
            held.resolve_held(
                stored, ALPHA, "keep-mine", why="Keep the authored edit.",
                seen=item.item_version, writer=writer,
            )
        path.write_bytes(authored)
        [item] = held.list_held(stored)
        held.resolve_held(
            stored, ALPHA, "keep-mine", why="Keep the authored edit.",
            seen=item.item_version, writer=writer,
        )
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(authored,)]
    assert projecting.run_pass().projected == 1
    assert relationship_files.strip_block(path.read_bytes()) == authored


def test_marker_free_recovery_preserves_an_identical_already_authored_row(
    stored, writer, projecting, importing, related_pages,
):
    source, _target = related_pages
    path = stored / ALPHA
    locator = f"{BETA}#lamp".encode()
    sample = next(line for line in path.read_bytes().splitlines(keepends=True) if locator in line)
    authored = source + b"\nAn example written by the author.\n" + sample
    commit(writer, puts=(write.PagePut(ALPHA, authored),))
    assert projecting.run_pass().projected == 1
    edited = authored + b"\nAn outside edit.\n"
    path.write_bytes(edited)

    assert importing.import_paths([ALPHA]).imported == [ALPHA]
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(edited,)]
    assert projecting.run_pass().projected == 1
    assert relationship_files.strip_block(path.read_bytes()) == edited


@pytest.mark.parametrize("changed", ["relationship", "canonical page"])
def test_keep_mine_leaves_marker_free_bytes_held_if_the_projection_changed(
    stored, writer, importing, related_pages, changed,
):
    source, _target = related_pages
    path = stored / ALPHA
    damaged = source + f"\n{BETA}#lamp\n".encode()
    canonical = source
    if changed == "canonical page":
        canonical += b"\nA governed write.\n"
        commit(writer, puts=(write.PagePut(ALPHA, canonical),))
    path.write_bytes(damaged)
    assert importing.import_paths([ALPHA]).held == [ALPHA]
    if changed == "relationship":
        commit(writer, relationship_change=relationships.Change(
            actor="owner",
            retired=(relationships.Retirement("link-id"),),
        ))

    with library_scope():
        [item] = held.list_held(stored)
        with pytest.raises(OpError, match="last managed relations block cannot be verified"):
            held.resolve_held(
                stored, ALPHA, "keep-mine", why="Keep the outside edit.",
                seen=item.item_version, writer=writer,
            )
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(canonical,)]
    assert path.read_bytes() == damaged


def test_restricted_hold_listing_keeps_metadata_for_a_proven_block_with_an_authored_edit(
    stored, writer, importing, related_pages,
):
    from test_vault_store_readers import EXTERNAL, restrict_external

    source, _target = related_pages
    restrict_external(stored, 'paths: ["Notes/Beta.md"]')
    path = stored / ALPHA
    projection = path.read_bytes()[len(source):]
    authored = source + f"\nSee [[{BETA}#lamp]].\n".encode()
    commit(writer, relationship_change=relationships.Change(
        actor="owner",
        retired=(relationships.Retirement("link-id"),),
    ))
    path.write_bytes(authored + projection)

    assert importing.import_paths([ALPHA]).held == [ALPHA]
    with request_scope(EXTERNAL):
        [item] = held_operation.listing(stored)["items"]
        assert item["path"] == ALPHA
        assert item["file"]["sha256"] == sha(authored)
        assert held.person_file_bytes(stored, ALPHA) == authored


def test_an_outside_rename_of_a_projected_target_keeps_the_relation_and_updates_its_locator(
    stored, writer, projecting, importing, related_pages,
):
    _source, target = related_pages
    moved = f"{NOTES}/Lantern.md"
    old_artifact = stored / relationship_files.path_for(BETA)
    assert old_artifact.is_file()
    assert (stored / BETA).read_bytes() != target
    old_parts = stored / extraction_parts.folder_for(Path(BETA))
    old_parts.mkdir()
    part = old_parts / "editor-note.md"
    part.write_bytes(PERSON)
    (stored / BETA).rename(stored / moved)

    importing.import_paths([BETA, moved])

    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", moved) == [(target,)]
    assert not rows(stored, "SELECT path FROM store_pages WHERE path = ?", BETA)
    derivation.drain(stored, writer)
    assert not projecting.run_pass().deferred
    assert not old_artifact.exists()
    assert part.read_bytes() == PERSON
    assert relationship_files.strip_block((stored / moved).read_bytes()) == target
    new_artifact = stored / relationship_files.path_for(moved)
    with new_artifact.open("rb") as encoded:
        assert relationship_files.parse(encoded).source == moved
    with (stored / relationship_files.path_for(ALPHA)).open("rb") as encoded:
        portable = relationship_files.parse(encoded)
    assert [(unit.id, unit.parent_path) for unit in portable.target_units] == [("lamp-id", moved)]
    assert [(edge.id, edge.source_unit_id, edge.target_unit_id) for edge in portable.relationships] == [
        ("link-id", "tide-id", "lamp-id"),
    ]
    assert not rows(stored, "SELECT path FROM store_held")


@pytest.mark.parametrize("with_relationship", [False, True], ids=["plain", "related"])
def test_replacing_the_old_page_before_projection_leaves_a_restorable_vault(
    stored, writer, projecting, importing, related_pages, tmp_path, with_relationship,
):
    moved = f"{NOTES}/Lantern.md"
    (stored / BETA).rename(stored / moved)
    assert importing.import_paths([BETA, moved]).moved == {moved: BETA}

    replacement = b"# Replacement\n\n- [rule] Check the bells. ^bells\n"
    relationship_change = None
    if with_relationship:
        relationship_change = relationships.Change(
            actor="owner",
            identities=(relationships.UnitIdentity("bells-id", BETA, "bells"),),
            added=(relationships.Relationship("bells-link", "bells-id", "supports", "tide-id"),),
        )
    commit(writer, puts=(write.PagePut(BETA, replacement),), relationship_change=relationship_change)
    derivation.drain(stored, writer)
    assert not projecting.run_pass().deferred

    assert relationship_files.strip_block((stored / BETA).read_bytes()) == replacement
    artifact = stored / relationship_files.path_for(BETA)
    if with_relationship:
        with artifact.open("rb") as encoded:
            portable = relationship_files.parse(encoded)
        assert [unit.id for unit in portable.units] == ["bells-id"]
    else:
        assert not artifact.exists()
    with connection.open_writer(tmp_path / "restored.sqlite", lease_check=lambda: True) as fresh:
        migrate.stage(stored, fresh.connection, tmp_path / "expected.sqlite")
        assert fresh.connection.execute(
            "SELECT parent_path FROM store_unit_ids WHERE id='lamp-id'"
        ).fetchone() == (moved,)


# -- the rehearsal ---------------------------------------------------------------------------------

KINDS = ("append", "inline", "property", "crlf")


def edited(kind, text, token):
    """The page as an editor would save it: appended, edited in a line, a new property, CRLF."""
    marker = f"\n- [observation] Rehearsal edit {token}\n"
    if kind == "append":
        return text.rstrip("\n") + "\n" + marker
    if kind == "inline":
        at = text.index("\n---\n", 4) + 5
        end = text.index("\n", at)
        return text[:end] + f" {token}" + text[end:]
    if kind == "property":
        return text[:4] + f"rehearsal: {token}\n" + text[4:]
    return (text.rstrip("\n") + "\n" + marker).replace("\n", "\r\n")


def outcome(root, rel, since):
    """What the store's rows say became of ``rel`` after revision ``since``."""
    held = rows(root, "SELECT kind FROM store_held WHERE path = ?", rel)
    if held:
        return f"held {held[0][0]}"
    operations = {
        operation
        for (operation,) in rows(
            root,
            "SELECT operation FROM store_audit WHERE path = ? AND revision > ?",
            rel,
            since,
        )
    }
    for name in ("move", "import"):
        if name in operations:
            return {"move": "moved", "import": "imported"}[name]
    return "unchanged"


def test_the_rehearsal_of_28_outside_edits_ends_as_the_design_promises(
    stored, writer, projecting, importing
):
    """An importer that overwrites a person's bytes, imports an edit that raced a store write,
    misses a delete, a rename or a new file, or relies on size and mtime to see a change."""
    pool = [generated(number) for number in range(30)]
    commit(writer, puts=tuple(write.PagePut(rel, generated_bytes(n)) for n, rel in enumerate(pool)))
    assert projecting.run_pass().projected == 30
    base = revision(stored)
    fresh = iter(pool)
    cases = []  # (kind, path, expected outcome)
    events, moves = [], {}
    tokens = itertools.count(1)

    def person_writes(rel, body):
        (stored / rel).write_bytes(body)

    for number in range(16):  # clean edits
        kind, rel = KINDS[number % 4], next(fresh)
        text = (stored / rel).read_text(encoding="utf-8")
        person_writes(rel, edited(kind, text, f"zqreh{next(tokens):04d}").encode())
        events.append(rel)
        cases.append((kind, rel, "imported"))
    for _ in range(2):  # touched, bytes unchanged
        rel = next(fresh)
        os.utime(stored / rel)
        events.append(rel)
        cases.append(("touch", rel, "unchanged"))
    same_size = []
    for _ in range(2):  # an edit that keeps size and mtime, and whose event never arrives
        rel = next(fresh)
        before = (stored / rel).stat()
        body = bytearray((stored / rel).read_bytes())
        at = body.index(b"keeper")
        body[at : at + 6] = b"sleeper"[:6]
        person_writes(rel, bytes(body))
        os.utime(stored / rel, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert (stored / rel).stat().st_size == before.st_size
        same_size.append(rel)
        cases.append(("same size and mtime", rel, "imported by the sweep only"))
    for _ in range(2):  # a store write is queued, the projector has not run, a person edits
        rel = next(fresh)
        commit(writer, **put(rel, generated_bytes(99)))
        person_writes(rel, PERSON + rel.encode())
        events.append(rel)
        cases.append(("edit against a queued store write", rel, "held edit"))
    for _ in range(2):
        rel = next(fresh)
        (stored / rel).unlink()
        events.append(rel)
        cases.append(("delete", rel, "held delete"))
    renamed = []
    for hinted in (True, False):
        old = next(fresh)
        new = f"{GENERATED}/Renamed-{Path(old).name}"
        (stored / old).rename(stored / new)
        events.extend((old, new))
        if hinted:
            moves[new] = old
        renamed.append((old, new))
        cases.append(
            ("rename" + (" with a move event" if hinted else " paired by hash"), new, "moved")
        )
    create = f"{NOTES}/Insights/outside-create.md"
    (stored / create).parent.mkdir(exist_ok=True)
    person_writes(create, b"# Created outside\n\nA new page that a person saved.\n")
    events.append(create)
    cases.append(("new file", create, "imported"))

    importing.import_paths(events, moves)

    # The projector now runs, and then a person edits a path with a store write queued.
    racing = next(fresh)
    commit(writer, **put(racing, generated_bytes(98)))
    person_writes(racing, PERSON + racing.encode())
    projecting.run_pass()
    importing.import_paths([racing])
    cases.append(("edit against a queued store write, projector running", racing, "held edit"))

    pending = {rel: outcome(stored, rel, base) for rel in same_size}
    swept = importing.sweep()
    pages_before_pass = {
        rel: (stored / rel).read_bytes() for _, rel, _ in cases if (stored / rel).exists()
    }
    projecting.run_pass()

    table = []
    for kind, rel, expected in cases:
        actual = outcome(stored, rel, base)
        if kind == "same size and mtime":
            actual = (
                "imported by the sweep only"
                if (pending[rel], actual) == ("unchanged", "imported")
                else actual
            )
        table.append((kind, expected, actual))
    print("\n28-edit rehearsal (case, expected, actual)")
    for kind, expected, actual in table:
        print(f"  {kind:<56} {expected:<28} {actual}")
    assert len(table) == 28
    assert [(k, e, a) for k, e, a in table if e != a] == []

    assert swept.imported == sorted(same_size) and swept.held == [] and not swept.moved
    for _, rel, expected in cases:
        if expected in ("imported", "imported by the sweep only"):
            assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", rel) == [
                ((stored / rel).read_bytes(),)
            ]
            assert rows(stored, "SELECT sha256, canonical_sha256 FROM store_manifest WHERE path = ?", rel) == [
                (sha((stored / rel).read_bytes()), None)
            ]
            assert imports(stored, rel) == [(rel, "outside editor")], "one import for each edit"
        elif expected == "held edit":
            held = rows(stored, "SELECT body, sha256 FROM store_held WHERE path = ?", rel)
            assert held == [(PERSON + rel.encode(), sha(PERSON + rel.encode()))]
            assert (stored / rel).read_bytes() == PERSON + rel.encode(), "no Markdown overwritten"
            assert rows(
                stored, "SELECT operation FROM store_projection_queue WHERE path = ?", rel
            ) == [("write",)]
        elif expected == "held delete":
            assert not (stored / rel).exists()
            assert len(rows(stored, "SELECT path FROM store_pages WHERE path = ?", rel)) == 1
        elif expected == "moved":
            old = dict((new, old) for old, new in renamed)[rel]
            assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", rel) == [
                ((stored / rel).read_bytes(),)
            ]
            assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", old) == []
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(5,)]
    assert pages_before_pass == {rel: (stored / rel).read_bytes() for rel in pages_before_pass}, (
        "the projector's later pass overwrote or removed a file"
    )
    assert importing.sweep().settled == 0 and importing.import_paths(events, moves).settled == 0


# -- one behaviour each ----------------------------------------------------------------------------


def test_one_held_path_edited_twice_is_one_row_with_the_latest_bytes(
    stored, writer, importing, monkeypatch
):
    """An importer that adds a held row for each save, loses the first detection time, or rewrites
    a hold whose bytes did not change."""
    clock = itertools.count(1)
    monkeypatch.setattr(write, "timestamp", lambda: f"2026-11-{next(clock):02d}T00:00:00Z")
    commit(writer, **put(ALPHA, STORE_BYTES))

    (stored / ALPHA).write_bytes(PERSON)
    importing.import_paths([ALPHA])
    detected = rows(stored, "SELECT detected_at FROM store_held WHERE path = ?", ALPHA)[0][0]
    (stored / ALPHA).write_bytes(LATER)
    importing.import_paths([ALPHA])
    unchanged = importing.import_paths([ALPHA])

    assert rows(stored, "SELECT kind, body, sha256, detected_at FROM store_held") == [
        ("edit", LATER, sha(LATER), detected)
    ]
    assert (unchanged.held, unchanged.unchanged) == ([], 1), "a hold with the same bytes is left"
    assert imports(stored) == []
    assert (stored / ALPHA).read_bytes() == LATER


def test_replaying_exomems_own_projections_imports_nothing_and_holds_nothing(
    stored, writer, projecting, importing
):
    """An importer that takes Evermatter's own projection for a person's edit: the file a pass wrote,
    one that a kill left before its manifest row, or older bytes of a revision still queued."""
    drifter = f"{NOTES}/Drifter.md"
    commit(writer, **put(drifter, b"# Drifter\n"))
    projecting.run_pass()
    gamma = f"{NOTES}/Gamma.md"
    commit(
        writer,
        puts=(write.PagePut(gamma, b"# Gamma\n"), write.PagePut(ALPHA, STORE_BYTES)),
        deletes=(write.PageDelete(BETA),),
        moves=(write.PageMove(drifter, f"{NOTES}/Archive/Drifter.md"),),
    )
    projecting.run_pass()
    touched = [gamma, ALPHA, BETA, drifter, f"{NOTES}/Archive/Drifter.md"]

    after_a_pass = importing.import_paths(touched)
    swept = importing.sweep()

    assert (after_a_pass.settled, swept.settled) == (0, 0)
    # A projection that died before its manifest row, and then a newer revision queued over it.
    commit(writer, **put(gamma, b"# Gamma\n\nVersion two.\n"))
    (stored / gamma).write_bytes(b"# Gamma\n\nVersion two.\n")
    commit(writer, **put(gamma, b"# Gamma\n\nVersion three.\n"))
    after_a_kill = importing.import_paths([gamma])

    assert after_a_kill.settled == 0
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert imports(stored) == []


def test_a_killed_importer_leaves_no_duplicate_imports(stored):
    """An importer that imports a path twice after a restart, or that loses an edit that its
    killed run did not reach."""
    paths = [generated(number) for number in range(12)]
    root = stored
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writing = CollectionWriter(root, handle)
        commit(
            writing,
            puts=tuple(write.PagePut(rel, generated_bytes(n)) for n, rel in enumerate(paths)),
        )
        projector.Projector(root, run=lambda work: work(writing)).run_pass()
    for number, rel in enumerate(paths):
        (root / rel).write_bytes(generated_bytes(number) + b"A person added this line.\n")

    child = multiprocessing.get_context("spawn").Process(
        target=_import_and_die, args=(dict(os.environ), root, 5)
    )
    child.start()
    child.join(300)
    assert child.exitcode == KILLED, "the child must be killed inside the fifth import"
    done = {path for path, _ in imports(root)}
    assert len(done) == 4, "each import before the kill is durable on its own"

    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        writing = CollectionWriter(root, handle)
        restarted = importer.Importer(root, run=lambda work: work(writing))
        first = restarted.sweep()
        second = restarted.sweep()

    assert sorted(first.imported) == sorted(set(paths) - done), (
        "the restart takes up where it stopped"
    )
    assert second.settled == 0
    assert sorted(path for path, _ in imports(root)) == sorted(paths), "one import for each path"
    for rel in paths:
        assert rows(root, "SELECT body FROM store_pages WHERE path = ?", rel) == [
            ((root / rel).read_bytes(),)
        ]
    assert rows(root, "SELECT COUNT(*) FROM store_held") == [(0,)]


def _import_and_die(environment, root, countdown):
    """One importer sweep in a fresh interpreter that the operating system kills partway through."""
    os.environ.clear()
    os.environ.update(environment)
    seen = set()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:

        def trace(statement):
            # SQLite reports a statement once per step, so the expanded text counts each audit row.
            if statement.startswith("INSERT INTO store_audit"):
                seen.add(statement)
                if len(seen) == countdown:
                    kill_self()

        handle.connection.set_trace_callback(trace)
        importer.Importer(root, run=lambda work: work(CollectionWriter(root, handle))).sweep()
    os._exit(0)


def test_a_binary_that_changes_or_disappears_is_recorded_from_the_disk(stored, writer, importing):
    """An importer that forgets a changed binary's new hash, keeps the record of a binary that a
    person deleted, holds a delete that has no bytes to keep, or records a binary that a queued
    store delete is about to remove."""
    (stored / DIAGRAM).write_bytes(DIAGRAM_BYTES + b"edited")
    fresh = f"{NOTES}/new-diagram.bin"
    (stored / fresh).write_bytes(b"\x00\x01\x02")

    report = importing.import_paths([DIAGRAM, fresh])

    assert sorted(report.imported) == sorted([DIAGRAM, fresh])
    assert rows(stored, "SELECT sha256, size FROM store_binaries WHERE path = ?", DIAGRAM) == [
        (sha(DIAGRAM_BYTES + b"edited"), len(DIAGRAM_BYTES) + 6)
    ]
    assert imports(stored, fresh) == [(fresh, "outside editor")]

    (stored / DIAGRAM).unlink()
    gone = importing.import_paths([DIAGRAM])

    assert (gone.removed, gone.held) == ([DIAGRAM], [])
    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", DIAGRAM) == []
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert rows(
        stored, "SELECT operation FROM store_projection_queue WHERE path = ?", DIAGRAM
    ) == [], "a queued delete would remove the file that a person restores next"
    assert rows(
        stored, "SELECT origin FROM store_audit WHERE operation = 'delete' AND path = ?", DIAGRAM
    ) == [("outside editor",)]

    commit(writer, binary_deletes=(write.BinaryDelete(fresh),))
    (stored / fresh).write_bytes(b"\x09\x09")
    raced = importing.import_paths([fresh])
    assert raced.held == [fresh], "a changed file under a queued delete is held, not recorded"
    assert rows(stored, "SELECT kind, body, sha256 FROM store_held WHERE path = ?", fresh) == [
        ("edit", None, sha(b"\x09\x09"))
    ]
    assert (stored / fresh).read_bytes() == b"\x09\x09"


def test_an_import_that_settles_a_held_binary_ends_the_hold_in_the_same_commit(
    stored, writer, importing
):
    """An importer that names a held binary's row wrongly, so that the commit conflicts and holds
    the path again, or that clears the hold in a second step that a kill can leave undone."""
    held = f"{NOTES}/held-diagram.bin"
    (stored / held).write_bytes(b"\x00\x01")
    importing.import_paths([held])
    commit(writer, binary_deletes=(write.BinaryDelete(held),))
    (stored / held).write_bytes(b"\x09\x09")
    assert importing.import_paths([held]).held == [held]
    commit(writer, binaries=(write.BinaryRecord(held, sha(b"\x00\x01"), 2),))
    (stored / held).write_bytes(b"\x08\x08")
    before = revision(stored)

    settled = importing.import_paths([held])

    assert (settled.imported, settled.held) == ([held], [])
    assert rows(stored, "SELECT COUNT(*) FROM store_held WHERE path = ?", held) == [(0,)]
    assert revision(stored) == before + 1, "the record and the end of the hold are one revision"
    assert rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", held) == [
        (sha(b"\x08\x08"),)
    ]


def test_a_renamed_binary_moves_its_record_by_hash(stored, importing):
    """An importer that records a renamed binary as a new file and a deleted one, or pairs two
    binaries that only share a name."""
    renamed = f"{NOTES}/renamed-diagram.bin"
    (stored / DIAGRAM).rename(stored / renamed)

    report = importing.import_paths([DIAGRAM, renamed])

    assert report.moved == {renamed: DIAGRAM} and report.held == [] and report.removed == []
    assert rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", renamed) == [
        (sha(DIAGRAM_BYTES),)
    ]
    assert rows(stored, "SELECT path FROM store_binaries WHERE path = ?", DIAGRAM) == []
    assert rows(stored, "SELECT COUNT(*) FROM store_projection_queue") == [(0,)]
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert importing.sweep().settled == 0


def test_an_edit_too_large_to_copy_is_held_by_its_hash_and_stays_on_disk(
    stored, writer, importing, monkeypatch
):
    """An importer that loads a huge file into a hold or into the store, or that drops it."""
    monkeypatch.setattr(projector, "HELD_BODY_LIMIT", len(PERSON) - 1)

    report = importing.import_paths([ALPHA]) if (stored / ALPHA).write_bytes(PERSON) else None

    assert report is not None and report.held == [ALPHA] and report.imported == []
    assert rows(stored, "SELECT kind, body, sha256 FROM store_held WHERE path = ?", ALPHA) == [
        ("edit", None, sha(PERSON))
    ]
    assert (stored / ALPHA).read_bytes() == PERSON
    assert imports(stored) == []


def test_a_path_the_importer_cannot_read_is_reported_and_never_taken_for_a_delete(
    stored, writer, importing
):
    """An importer that reads a refusal, a symlink or an unreadable folder as a deleted page, and
    holds or imports it."""
    target = stored / "outside-target.md"
    target.write_bytes(PERSON)
    (stored / ALPHA).unlink()
    (stored / ALPHA).symlink_to(target)
    folder = stored / "Knowledge Base" / "Sources"
    # A POSIX mode is the only way to make this folder unreadable; Windows has no such mode, so
    # there the test covers the symlink refusal alone.
    if os.name == "posix" and os.geteuid() != 0:
        folder.chmod(0)
    try:
        events = importing.import_paths([ALPHA])
        swept = importing.sweep()
    finally:
        folder.chmod(0o755)

    assert ALPHA in events.unjudged and (events.held, events.imported) == ([], [])
    assert swept.held == [], "a refusal and a partial walk are not deletes"
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert len(rows(stored, "SELECT path FROM store_pages WHERE path = ?", ALPHA)) == 1


def cold_differences(root, scratch):
    """The derived tables of the store that differ from a cold derivation of the vault's files."""
    expected = scratch / "expected.sqlite"
    expected.unlink(missing_ok=True)
    verify.derive_expected(root, expected)
    with closing(sqlite3.connect(connection.store_path(root))) as store:
        comparison = verify.compare_tables(store, expected)
    assert comparison.tables, "a comparison of no table proves nothing"
    return comparison.differences


def test_an_outside_edit_leaves_rows_that_equal_a_cold_derivation_of_the_files(
    stored, importing, tmp_path
):
    """An importer that imports a collection layer's file into the store's pages, or leaves the
    search, graph and identity rows of an edited file stale, so that a search finds old text."""
    layer = stored / UNOWNED
    original = layer.read_bytes()
    assert cold_differences(stored, tmp_path) == (), "the vault starts equal to its derivation"
    before = revision(stored)
    layer.write_bytes(original)
    assert importing.import_paths([UNOWNED]).settled == 0
    assert revision(stored) == before, "a file with the bytes that its rows describe is current"

    edited_layer = original + b"\nThe harbour master keeps the tide ledger.\n"
    layer.write_bytes(edited_layer)
    alpha = (stored / ALPHA).read_text(encoding="utf-8")
    (stored / ALPHA).write_text(alpha + "\nThe heron fishes at low tide.\n", encoding="utf-8")
    report = importing.import_paths([UNOWNED, ALPHA])

    assert (report.refreshed, report.imported, report.held) == ([UNOWNED], [ALPHA], [])
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", UNOWNED) == []
    assert rows(stored, "SELECT content_hash FROM pages WHERE path = ?", UNOWNED) == [
        (sha(edited_layer),)
    ]
    assert rows(stored, "SELECT path FROM store_audit WHERE path = ?", UNOWNED) == [], (
        "the store keeps no page, record or audit row for a file that it does not own"
    )
    assert cold_differences(stored, tmp_path) == ()

    layer.write_bytes(edited_layer + b"Saved again, with no event.\n")
    swept = importing.sweep()
    assert swept.refreshed == [UNOWNED], "the sweep finds a stale row without an event"
    assert cold_differences(stored, tmp_path) == ()
    assert importing.sweep().settled == 0, "a refreshed file is current: the next sweep is quiet"

    layer.unlink()
    assert importing.import_paths([UNOWNED]).refreshed == [UNOWNED]
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", UNOWNED) == []


def test_a_file_whose_rows_the_recall_policy_withholds_is_refreshed_once(
    stored, importing, monkeypatch
):
    """An importer that commits a refresh for the same bytes at every event or sweep, so that a
    file that has no rows by policy moves the store's revision without end."""
    monkeypatch.setattr("evermatter.recall_policy.admits_markdown_content", lambda *args: False)
    loose = stored / "Outside" / "Withheld.md"
    loose.parent.mkdir()
    loose.write_bytes(b"# Withheld\n\nA page that recall policy keeps out of the search rows.\n")

    first = importing.import_paths(["Outside/Withheld.md"])
    before = revision(stored)
    again = importing.import_paths(["Outside/Withheld.md"])

    assert first.refreshed == ["Outside/Withheld.md"]
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", "Outside/Withheld.md") == []
    assert (again.settled, revision(stored)) == (0, before)


def test_a_refused_refresh_of_a_new_file_is_asked_for_again(stored, writer):
    """An importer that remembers a new file as refreshed when the store refused the refresh, so
    that the file has no search rows until a person edits it again."""
    refusals = [write.NOT_OWNED]

    def run(work):
        if refusals:
            raise OpError(refusals.pop(), "the store refused the refresh")
        work(writer)

    refusing = importer.Importer(stored, run=run)
    fresh = stored / "Outside" / "Fresh.md"
    fresh.parent.mkdir()
    fresh.write_bytes(b"# Fresh\n\nA page that the harbour master added outside Evermatter.\n")

    first = refusing.import_paths(["Outside/Fresh.md"])
    assert first.unjudged == {"Outside/Fresh.md": write.NOT_OWNED} and first.refreshed == []
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", "Outside/Fresh.md") == []

    again = refusing.sweep()

    assert "Outside/Fresh.md" in again.refreshed
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", "Outside/Fresh.md") != []


def test_a_sweep_that_leaves_an_unowned_file_unjudged_records_no_freshness_for_unowned_rows(
    stored, writer
):
    """A partial sweep that reads as complete: status dates the rows of the files that the store
    does not own from a sweep that left one of those files with no rows."""
    refusals = [write.NOT_OWNED]

    def run(work):
        if refusals:
            raise OpError(refusals.pop(), "the store refused the refresh")
        work(writer)

    refusing = importer.Importer(stored, run=run)
    fresh = stored / "Outside" / "Fresh.md"
    fresh.parent.mkdir()
    fresh.write_bytes(b"# Fresh\n\nA page that the harbour master added with no event.\n")

    partial = refusing.sweep()

    assert partial.unjudged == {"Outside/Fresh.md": write.NOT_OWNED}
    assert mode.status(stored)["unowned_rows_as_of"] is None

    complete = refusing.sweep()

    assert complete.unjudged == {} and "Outside/Fresh.md" in complete.refreshed
    assert mode.status(stored)["unowned_rows_as_of"] is not None


def test_a_sweep_refreshes_a_new_markdown_file_that_no_event_named(stored, importing, tmp_path):
    """An importer that finds an unowned file only through rows that exist, so that a file added
    while no watcher ran has no search rows, and a sweep that hides what its walk cost."""
    fresh = stored / "Outside" / "Fresh.md"
    fresh.parent.mkdir()
    fresh.write_bytes(b"# Fresh\n\nA page that the harbour master added with no event.\n")

    swept = importing.sweep()

    assert swept.refreshed == ["Outside/Fresh.md"]
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", "Outside/Fresh.md") != []
    assert cold_differences(stored, tmp_path) == ()
    assert swept.corpus_files >= 2 and swept.corpus_seconds > 0, "the walk's cost is reported"
    assert importing.sweep().refreshed == [], "a refreshed file is current: the next sweep is quiet"


def test_a_sweep_asks_the_recall_policy_about_no_page_that_the_store_holds(stored, importing, monkeypatch):
    """A corpus walk that asks the policy about each stored page, so that the sweep of a vault whose pages
    the store holds costs the most for answers that it drops, or a walk that misses a file by leaving them out."""
    fresh = stored / "Outside" / "Fresh.md"
    fresh.parent.mkdir()
    fresh.write_bytes(b"# Fresh\n\nA page that the harbour master added with no event.\n")
    everything = {path.relative_to(stored).as_posix() for path in lexstore.corpus_paths(stored)}
    held_pages = {rel for (rel,) in rows(stored, "SELECT path FROM store_pages")}
    asked, opened, walks = [], [], []
    on_disk = {path.relative_to(stored).as_posix() for path in (*walk_vault_md(stored), *find._walk_md(managed_root(stored)))}
    candidate, stored_page, walk = recall_policy.is_recall_candidate, recall_policy._stored_page, lexstore.corpus_outside

    def counted(root, held):
        with monkeypatch.context() as patched:
            patched.setattr(
                recall_policy, "is_recall_candidate",
                lambda root, path: asked.append(Path(path).relative_to(stored).as_posix()) or candidate(root, path),
            )
            patched.setattr(recall_policy, "_stored_page", lambda root, rel: opened.append(rel) or stored_page(root, rel))
            found = walk(root, held)
        walks.append(found)
        return found

    monkeypatch.setattr(lexstore, "corpus_outside", counted)

    swept = importing.sweep()

    assert everything & held_pages and "Outside/Fresh.md" in asked
    assert not held_pages & set(asked), "the policy was asked about a page that the store holds"
    assert opened == [], "a page opened a store reader of its own"
    ((outside, reached),) = walks
    assert sorted(outside) == sorted(everything - held_pages)
    assert swept.corpus_files == reached == len(everything | (held_pages & on_disk)), "the count names every file it reached"
    assert swept.refreshed == ["Outside/Fresh.md"]


def test_a_sync_conflict_copy_of_an_unowned_file_gets_no_rows(stored, importing, tmp_path):
    """An importer that judges an unowned file by the Markdown suffix alone, so that a conflict
    copy that no corpus walk keeps enters the search rows through its event."""
    outside = stored / "Outside"
    outside.mkdir()
    (outside / "Fresh.md").write_bytes(b"# Fresh\n\nThe harbour master keeps this page.\n")
    copy = "Outside/Fresh.sync-conflict-20260101-120000-ABCDEFG.md"
    (stored / copy).write_bytes(b"# Fresh\n\nThe other device's copy of the page.\n")

    by_event = importing.import_paths([copy, "Outside/Fresh.md"])
    swept = importing.sweep()

    assert by_event.refreshed == ["Outside/Fresh.md"] and swept.refreshed == []
    assert rows(stored, "SELECT path FROM pages WHERE path = ?", copy) == []
    assert cold_differences(stored, tmp_path) == ()


def test_a_markdown_file_at_the_vault_root_is_imported_by_a_sweep_and_an_event(
    stored, importing, tmp_path
):
    """An importer that cannot open the folder of a file at the vault root, so that a note kept
    next to the Knowledge Base folder never reaches the search rows."""
    (stored / "Home.md").write_bytes(b"# Home\n\nThe lighthouse keeper keeps this page here.\n")
    (stored / "Landing.md").write_bytes(b"# Landing\n\nThe pilot reads this page first.\n")

    by_event = importing.import_paths(["Home.md"])
    swept = importing.sweep()

    assert by_event.refreshed == ["Home.md"] and not by_event.unjudged
    assert swept.refreshed == ["Landing.md"] and not swept.unjudged
    for rel in ("Home.md", "Landing.md"):
        assert rows(stored, "SELECT path FROM pages WHERE path = ?", rel) != []
    assert cold_differences(stored, tmp_path) == ()


def test_a_file_restored_where_the_stores_life_of_the_path_ended_is_imported(
    stored, writer, projecting, importing
):
    """An importer that takes the bytes of a deleted, moved or removed path for Evermatter's own, so
    that a person's restore is neither imported nor held and the store never learns of it."""
    original = {rel: (stored / rel).read_bytes() for rel in (ALPHA, BETA, DIAGRAM)}
    moved = f"{NOTES}/Archive/Alpha.md"
    commit(
        writer,
        deletes=(write.PageDelete(BETA),),
        moves=(write.PageMove(ALPHA, moved),),
        binary_deletes=(write.BinaryDelete(DIAGRAM),),
    )
    projecting.run_pass()
    assert not any((stored / rel).exists() for rel in (ALPHA, BETA, DIAGRAM))
    for rel, body in original.items():
        (stored / rel).write_bytes(body)

    report = importing.import_paths([ALPHA, BETA, DIAGRAM])

    assert sorted(report.imported) == sorted([ALPHA, BETA, DIAGRAM]) and report.held == []
    for rel in (ALPHA, BETA):
        stored_body = rows(stored, "SELECT body FROM store_pages WHERE path = ?", rel)
        assert stored_body == [(original[rel],)]
    assert rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", DIAGRAM) == [
        (sha(DIAGRAM_BYTES),)
    ]
    assert sorted(path for path, _ in imports(stored)) == sorted([ALPHA, BETA, DIAGRAM])
    projecting.run_pass()
    assert {rel: (stored / rel).read_bytes() for rel in original} == original


def test_a_move_after_a_kill_that_lost_the_manifest_row_removes_the_old_file_and_imports_nothing(
    stored, writer, projecting, importing
):
    """A projector or importer that takes the leftover file of a moved page for a person's edit,
    so that the store ends with the page at both its old path and its new one."""
    old, new = f"{NOTES}/Gamma.md", f"{NOTES}/Elsewhere/Gamma.md"
    body = b"# Gamma\n\nA page that a kill left on disk without a manifest row.\n"
    commit(writer, **put(old, body))
    (stored / old).write_bytes(body)
    assert rows(stored, "SELECT COUNT(*) FROM store_manifest WHERE path = ?", old) == [(0,)]
    commit(writer, moves=(write.PageMove(old, new),))

    projecting.run_pass()
    report = importing.import_paths([old, new])

    assert not (stored / old).exists(), "the projector removed Evermatter's own leftover"
    assert (stored / new).read_bytes() == body
    assert rows(stored, "SELECT path FROM store_pages WHERE path IN (?, ?)", old, new) == [(new,)]
    assert (report.imported, report.held) == ([], [])
    assert imports(stored) == [] and rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]


def test_a_sweep_adopts_the_file_of_a_page_that_the_store_lost_though_a_manifest_row_remains(
    stored, writer, importing
):
    """A sweep that takes the file for Evermatter's own because a manifest row remembers its bytes: the
    store holds no page there, so no reader serves the file and nothing imports it later."""
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_pages WHERE path = ?", (ALPHA,))
    assert rows(stored, "SELECT COUNT(*) FROM store_manifest WHERE path = ?", ALPHA) == [(1,)]

    report = importing.sweep()

    assert report.imported == [ALPHA] and report.held == []
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [
        ((stored / ALPHA).read_bytes(),)
    ]
    assert importing.sweep().imported == [], "the page is the store's now: nothing is left to adopt"


def test_a_sweep_leaves_the_files_of_a_delete_and_a_move_that_the_projector_has_not_run(
    stored, writer, importing
):
    """A sweep that adopts the file of a page that Evermatter just deleted or moved, so that the page
    comes back at its old path before the projector removes the file."""
    commit(
        writer,
        deletes=(write.PageDelete(BETA),),
        moves=(write.PageMove(ALPHA, f"{NOTES}/Archive/Alpha.md"),),
    )
    assert (stored / BETA).exists() and (stored / ALPHA).exists()

    report = importing.sweep()

    assert (report.imported, report.held) == ([], [])
    assert rows(stored, "SELECT path FROM store_pages WHERE path IN (?, ?)", ALPHA, BETA) == []


def test_a_held_delete_clears_when_the_file_comes_back_with_exomems_bytes(stored, importing):
    """An importer that leaves a deleted page held after the person restored it, so that the hold
    waits for a review that has nothing to decide, or that drops a held delete when the file comes
    back with other bytes."""
    original = (stored / ALPHA).read_bytes()
    (stored / ALPHA).unlink()
    assert importing.import_paths([ALPHA]).held == [ALPHA]

    (stored / ALPHA).write_bytes(original)
    by_event = importing.import_paths([ALPHA])

    assert (by_event.cleared, by_event.held, by_event.imported) == ([ALPHA], [], [])
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert imports(stored) == [], "the bytes are the store's own: nothing is imported"

    (stored / ALPHA).unlink()
    assert importing.sweep().held == [ALPHA]
    (stored / ALPHA).write_bytes(original)
    assert importing.sweep().cleared == [ALPHA], "the sweep sees a restore with the recorded bytes"
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]

    (stored / ALPHA).unlink()
    importing.import_paths([ALPHA])
    (stored / ALPHA).write_bytes(PERSON)
    importing.import_paths([ALPHA])
    assert rows(stored, "SELECT kind, body FROM store_held WHERE path = ?", ALPHA) == [
        ("edit", PERSON)
    ], "other bytes replace the held delete, and a person's bytes are kept"


def test_a_clean_sweep_counts_every_path_it_examined_as_unchanged(stored, importing):
    """A report whose `unchanged` counts only some of the paths that were read, so that a sweep of
    a whole vault reads as if it had looked at a handful."""
    owned = sum(1 for _ in ownership.iter_owned(stored))
    # A raw Records item has an identity row and no lexical row; the sweep reads it too.
    unowned = [
        path
        for (path,) in rows(
            stored,
            "SELECT path FROM pages WHERE content_hash IS NOT NULL UNION SELECT path FROM identities",
        )
        if not importing.takes(path) and ownership.is_markdown(path)
    ]
    assert owned > 1 and unowned, "the generated vault has owned files and an unowned page"

    report = importing.sweep()

    assert (report.settled, report.unchanged) == (0, owned + len(unowned))


@pytest.fixture
def opened(monkeypatch):
    """The paths that the importer opens and hashes, in order: the sweep's walk and its settle."""
    paths = []
    observe = importer.Importer._observe

    def recording(filesystem, rel, report, **options):
        paths.append(rel)
        return observe(filesystem, rel, report, **options)

    monkeypatch.setattr(importer.Importer, "_observe", staticmethod(recording))
    return paths


def owned_paths(root):
    return {found.rel for found in ownership.iter_owned(root, include_relations=True)}


@pytest.mark.skipif(not importer.vault.STAT_GENERATION_TRUSTED, reason="the walk cannot witness change time")
def test_a_sweep_opens_no_file_whose_walk_shows_the_version_it_hashed_before(
    stored, importing, opened, monkeypatch
):
    """A sweep that opens and hashes every file of the vault each interval, however large, or one
    that trusts a version so far that it misses an edit that keeps the file's size."""
    monkeypatch.setattr(importer.vault, "GENERATION_RACY_WINDOW_NS", 0)
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    owned = owned_paths(stored)
    assert {ALPHA, DIAGRAM} <= owned

    first = importing.sweep()
    assert owned <= set(opened)
    opened.clear()
    second = importing.sweep()

    assert owned.isdisjoint(opened), "the second sweep opened no unchanged file"
    assert (first.settled, second.settled) == (0, 0) and second.unchanged == first.unchanged
    page = (stored / ALPHA).read_bytes().replace(b"logs the tide", b"logs the moon")
    (stored / ALPHA).write_bytes(page)
    body = bytearray(DIAGRAM_BYTES)
    body[0] ^= 0xFF
    (stored / DIAGRAM).write_bytes(bytes(body))
    opened.clear()

    third = importing.sweep()

    assert set(opened) & owned == {ALPHA, DIAGRAM}, "an edit that keeps the size changes the version"
    assert sorted(third.imported) == sorted([ALPHA, DIAGRAM])
    assert rows(stored, "SELECT body FROM store_pages WHERE path = ?", ALPHA) == [(page,)]
    assert rows(stored, "SELECT sha256 FROM store_binaries WHERE path = ?", DIAGRAM) == [
        (sha(bytes(body)),)
    ]


@pytest.mark.skipif(not importer.vault.STAT_GENERATION_TRUSTED, reason="the walk cannot witness change time")
def test_a_sweep_that_trusts_a_files_version_still_settles_a_lost_page_and_a_held_delete(
    stored, writer, importing, opened, monkeypatch
):
    """A sweep that takes a file whose version it trusts for unchanged without comparing its kept
    hash with the store's record and held deletes: a page that the store lost is never adopted, and
    a held delete waits for ever while the file holds the recorded bytes."""
    monkeypatch.setattr(importer.vault, "GENERATION_RACY_WINDOW_NS", 0)
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    importing.sweep()
    with writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_pages WHERE path = ?", (ALPHA,))
    # The hold that an event writes when it finds the file gone, here while the file stays in place.
    [(base, recorded)] = rows(stored, "SELECT revision, sha256 FROM store_manifest WHERE path = ?", BETA)
    [(revision_of_beta,)] = rows(stored, "SELECT revision FROM store_pages WHERE path = ?", BETA)
    with writer.handle.transaction(collection_free=True) as tx:
        projector.record_held(tx, BETA, projector.HELD_DELETE, base, revision_of_beta, recorded, None)
    opened.clear()

    report = importing.sweep()

    assert (report.imported, report.cleared) == ([ALPHA], [BETA])
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert set(opened) & owned_paths(stored) == {ALPHA, BETA}, "only the settle opened a file"


def test_a_sweep_rereads_files_when_the_walk_cannot_witness_change_time(stored, importing, opened, monkeypatch):
    """Only the handle can prove a binary unchanged. Reopening it need not stream all its bytes."""
    monkeypatch.setattr(importer.vault, "STAT_GENERATION_TRUSTED", False)
    monkeypatch.setattr(importer.vault, "GENERATION_RACY_WINDOW_NS", 0)
    monkeypatch.setattr(importer.edit_back, "SETTLE_SECONDS", 0)
    binary = stored / DIAGRAM
    reads = []
    digest = hashlib.file_digest

    def counting(stream, *args, **kwargs):
        if os.path.samefile(stream.fileno(), binary):
            reads.append(1)
        return digest(stream, *args, **kwargs)

    monkeypatch.setattr(hashlib, "file_digest", counting)
    importing.sweep()
    assert reads
    reads.clear()
    opened.clear()

    importing.sweep()

    assert owned_paths(stored) <= set(opened)
    assert not reads
    original = binary.stat()
    binary.write_bytes(bytes([DIAGRAM_BYTES[0] ^ 0xFF]) + DIAGRAM_BYTES[1:])
    os.utime(binary, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert importing.sweep().imported == [DIAGRAM]


def test_a_sweep_hashes_again_a_file_written_within_the_settling_window_of_its_hash(
    stored, importing, opened, monkeypatch
):
    """A sweep that trusts a version taken in the same clock tick as a write: a second write in that
    tick keeps every field of the version, and the sweep would never read its bytes."""
    monkeypatch.setattr(importer.vault, "GENERATION_RACY_WINDOW_NS", 3600 * 1_000_000_000)
    owned = owned_paths(stored)
    importing.sweep()
    opened.clear()

    importing.sweep()

    assert owned <= set(opened), "no version newer than the settling window is trusted"


def test_a_full_hash_pass_opens_every_file_whatever_its_version_shows(
    stored, importing, opened, monkeypatch
):
    """A sweep that never reads a trusted file again, so that an edit that keeps every field of its
    version (a coarse clock, a tool that restores times) stays unsettled for ever."""
    monkeypatch.setattr(importer.vault, "GENERATION_RACY_WINDOW_NS", 0)
    monkeypatch.setattr(importer, "FULL_HASH_SECONDS", 0)
    owned = owned_paths(stored)
    importing.sweep()
    opened.clear()

    importing.sweep()

    assert owned <= set(opened)


# -- the watcher -----------------------------------------------------------------------------------


class StoreThread:
    """One thread that owns the store's writer, as the service's store thread does."""

    def __init__(self, root):
        self._root = root
        self._jobs = queue.Queue()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        assert self._ready.wait(60)

    def _serve(self):
        path = connection.store_path(self._root)
        with connection.open_writer(path, lease_check=lambda: True) as handle:
            writing = CollectionWriter(self._root, handle)
            # The service's store thread runs every job with this binding, which is what lets a
            # governed batch commit; any other thread's batch is refused.
            preview._BOUND.set((self._root.resolve(), writing, False))
            self.ident = threading.get_ident()
            self._ready.set()
            while (job := self._jobs.get()) is not None:
                work, outcome_queue = job
                try:
                    work(writing)
                except BaseException as error:  # noqa: BLE001 - handed to the caller
                    outcome_queue.put(error)
                else:
                    outcome_queue.put(None)

    def run(self, work):
        outcome_queue = queue.Queue()
        self._jobs.put((work, outcome_queue))
        error = outcome_queue.get(timeout=120)
        if error is not None:
            raise error

    def close(self):
        self._jobs.put(None)
        self._thread.join(30)


@pytest.fixture
def store_thread(stored):
    thread = StoreThread(stored)
    yield thread
    thread.close()


def wait_for(condition, what, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.1)
    pytest.fail(f"timed out waiting for {what}")


def test_a_running_watcher_imports_a_save_and_a_rename_and_ignores_exomems_own_projection(
    stored, store_thread, monkeypatch
):
    """A watcher that never hands an editor's save or rename to the importer, or that imports or
    holds the file that the projector itself just wrote."""
    reports = []

    class Recording(importer.Importer):
        def import_paths(self, rels, moves=None):
            report = super().import_paths(rels, moves)
            reports.append((sorted(rels), report))
            return report

    watching = file_watcher.FileWatcher(
        stored, debounce_seconds=0.2, importer=Recording(stored, run=store_thread.run)
    )
    assert watching.start()
    try:
        assert watching.wait_until_seeded(120), "the first sweep ends the startup pass"
        (stored / ALPHA).write_bytes(PERSON)
        wait_for(lambda: read.owned_bytes(stored, ALPHA) == PERSON, "the saved page in the store")
        assert imports(stored, ALPHA) == [(ALPHA, "outside editor")]

        gamma = f"{NOTES}/Gamma.md"
        store_thread.run(lambda w: commit(w, **put(gamma, b"# Gamma\n")))
        projector.Projector(stored, run=store_thread.run).run_pass()
        wait_for(lambda: any(gamma in rels for rels, _ in reports), "the event of the projection")
        echo = next(report for rels, report in reports if gamma in rels)
        assert echo.settled == 0 and echo.unchanged >= 1
        assert imports(stored, gamma) == [] and rows(stored, "SELECT COUNT(*) FROM store_held") == [
            (0,)
        ]

        renamed = f"{NOTES}/Beta-renamed.md"
        os.rename(stored / BETA, stored / renamed)
        wait_for(
            lambda: rows(stored, "SELECT path FROM store_pages WHERE path = ?", renamed) != [],
            "the renamed page in the store",
        )
    finally:
        watching.stop()
    assert rows(stored, "SELECT path FROM store_pages WHERE path = ?", BETA) == []
    assert rows(
        stored, "SELECT origin FROM store_audit WHERE operation = 'move' AND path = ?", renamed
    ) == [("outside editor",)]


def test_the_service_gives_its_watcher_an_importer_only_for_a_store_mode_vault(
    vault,
    monkeypatch,
):
    """A service that sends a file-mode vault's events to the importer, or one that leaves a
    store-mode vault's events to the file-mode machinery."""
    monkeypatch.delenv("EVERMATTER_DISABLE_FILE_WATCHER", raising=False)
    assert server_runtime._create_file_watcher(vault)._importer is None

    assert migrate_apply(vault) == 0

    assert isinstance(server_runtime._create_file_watcher(vault)._importer, importer.Importer)


# -- two threads, and a file that changes between a read and its commit ----------------------------


def test_an_event_import_waits_for_a_sweep_in_flight_and_the_store_keeps_the_newest_bytes(
    stored, store_thread, monkeypatch
):
    """An importer whose sweep and event import overlap, so that a commit carries bytes that the
    other has since replaced and the store ends at the older ones."""
    settling = importer.Importer(stored, run=store_thread.run)
    real, paused, release = projector.observe, threading.Event(), threading.Event()

    def observe(filesystem, rel, **how):
        found = real(filesystem, rel, **how)
        if rel == ALPHA and how.get("keep_body") and threading.current_thread().name == "sweeper":
            if not paused.is_set():
                paused.set()
                assert release.wait(60), "the sweep was never released"
        return found

    monkeypatch.setattr(projector, "observe", observe)
    (stored / ALPHA).write_bytes(PERSON)
    reports = {}
    sweeper = threading.Thread(
        target=lambda: reports.update(sweep=settling.sweep()), name="sweeper"
    )
    sweeper.start()
    assert paused.wait(60), "the sweep reads the first save and stops before its commit"
    (stored / ALPHA).write_bytes(LATER)
    eventer = threading.Thread(
        target=lambda: reports.update(event=settling.import_paths([ALPHA])), name="eventer"
    )
    eventer.start()
    eventer.join(1.0)
    assert eventer.is_alive(), "the event import runs only after the sweep has settled"

    release.set()
    sweeper.join(60)
    eventer.join(60)

    assert read.owned_bytes(stored, ALPHA) == LATER == (stored / ALPHA).read_bytes()
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert reports["sweep"].unjudged == {ALPHA: importer.CHANGED_WHILE_READ}
    assert reports["event"].imported == [ALPHA]
    assert settling.sweep().settled == 0


def test_a_commit_of_bytes_read_before_a_newer_governed_write_is_skipped(
    stored, store_thread, monkeypatch
):
    """An importer that commits a person's older save over a governed write that was projected
    after the importer read the file, so that the store loses its newest page."""
    settling = importer.Importer(stored, run=store_thread.run)
    projection = projector.Projector(stored, run=store_thread.run)
    original = (stored / ALPHA).read_bytes()
    real, interleaved = projector.observe, []

    def observe(filesystem, rel, **how):
        found = real(filesystem, rel, **how)
        if rel == ALPHA and how.get("keep_body") and not interleaved:
            interleaved.append(rel)
            (stored / ALPHA).write_bytes(original)  # the person reverts their save
            store_thread.run(lambda w: commit(w, **put(ALPHA, STORE_BYTES)))
            projection.run_pass()  # the governed write reaches the file before the commit
        return found

    monkeypatch.setattr(projector, "observe", observe)
    (stored / ALPHA).write_bytes(PERSON)

    report = settling.import_paths([ALPHA])

    assert report.unjudged == {ALPHA: importer.CHANGED_WHILE_READ} and report.imported == []
    assert read.owned_bytes(stored, ALPHA) == STORE_BYTES == (stored / ALPHA).read_bytes()
    assert rows(stored, "SELECT COUNT(*) FROM store_held") == [(0,)]
    assert imports(stored) == []
    assert settling.import_paths([ALPHA]).settled == 0
