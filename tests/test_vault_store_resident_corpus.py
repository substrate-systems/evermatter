"""A store-mode save leaves the corpus and the resolvers resident, and they answer as a cold build does.

OpenSpec make-vault-store-canonical, task 2.2. The commit moves the corpus context and the resolvers
forward by the pages that it names (``find.on_store_commit``). That is only worth its saving if the
moved state equals the state that a build from nothing gives, for the pages that the store holds and for
the files that it does not own. The cost gate is ``test_vault_store_write_cost``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import os
import shutil
import stat
import threading
import time
import types
from contextlib import closing
from pathlib import Path

import pytest
import test_vault_store_held as held_suite
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_collection_link_values import ALPHA as TARGET_ID
from test_collection_link_values import _ready, append, log_text
from test_collection_row_references import path as collection_path
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (
    ALPHA,
    build_indexes,
    migrate_apply,
    rollback_apply,
    vault,  # noqa: F401  (the fixture that `stored` builds on)
)
from test_vault_store_served import worker_writes
from test_vault_store_write_cost import create, edit, grow

from evermatter import (
    commands,
    find,
    find_corpus,
    foreground_priority,
    freshness,
    note_types,
    page_citations,
    page_names,
    relation_registry,
    request_budget,
    semantic_contract,
    semantic_language_registry,
    state_paths,
    writer_lease,
)
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import (
    derivation,
    held,
    importer,
    mode,
    projector,
    read,
    rederive,
    relationships,
    resident_catalogue,
    write,
)

stored, writer, served = read_write.stored, read_write.writer, write_path.served

KB = "Knowledge Base"


def keep_file(root, rel, text="# A file the store does not own\n"):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def audit_point(root):
    with read.snapshot(root) as view:
        return view.audit_point()


def full_build(root, monkeypatch):
    """The corpus built from nothing, as an installation with the cache off builds it."""
    with monkeypatch.context() as scoped:
        scoped.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
        return semantic_contract.build_corpus_context(root)


def resident_build(root, monkeypatch):
    """The corpus a reader gets after a save, and how many walks of the vault it took."""
    walks = []
    census = semantic_contract._corpus_census

    def counting(*args, **kwargs):
        walks.append(args)
        return census(*args, **kwargs)

    monkeypatch.setattr(semantic_contract, "_corpus_census", counting)
    context = semantic_contract.build_corpus_context(root)
    monkeypatch.setattr(semantic_contract, "_corpus_census", census)
    return context, len(walks)


def maps(resolver):
    return (
        frozenset(resolver.full_paths), frozenset(resolver.kb_stripped), dict(resolver.stems),
        dict(resolver.titles), dict(resolver.candidates_by_key),
    )


def test_detached_corpus_replays_both_sides_of_moves_across_its_cursor(stored, writer, monkeypatch):
    """A rename between snapshots can make the scan miss a destination or see two owners."""
    worker_writes(monkeypatch)
    note = f"{KB}/Notes/First note.md"
    source = f"{KB}/Sources/First source.md"
    trash = f"{KB}/trash/First deleted note.md"
    moved_note = f"{KB}/Notes/Moved note.md"
    moved_source = f"{KB}/Sources/Moved source.md"
    moved_trash = f"{KB}/trash/Moved deleted note.md"
    note_id = "172e8736-8ece-4290-8cca-67af8c7d7800"
    source_id = "b9e35df0-9076-4442-9e83-a85ff572de30"
    trash_id = "aa972a3c-e33a-48b3-aa71-03f1afaa2802"
    keep_file(stored, "Reference/Manual.md")
    (stored / "Reference" / "Latin.md").write_bytes(b"# Caf\xe9\n")
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "seed the corpus scan",
        puts=(
            write.PagePut(note, f"---\nexomem_id: {note_id}\n---\n# First note\n".encode()),
            write.PagePut(source, (
                f"---\nexomem_id: {source_id}\ntype: source\n"
                "source_identity: {system: sample, record_id: specimen, revision: first}\n"
                f"capture_input_digest: {'a' * 64}\n---\n# First source\n"
            ).encode()),
            write.PagePut(
                trash, f"---\nexomem_id: {trash_id}\n---\n# First deleted note\n".encode()
            ),
        ),
    ))
    window = read.StoreSnapshot.pages_after
    ready = []
    moved = []

    def observe_window(view, *, after, limit):
        rows = window(view, after=after, limit=limit)
        if rows and rows[-1].path == trash:
            ready.append(view)
        return rows

    def move_after_window():
        if ready:
            view = ready.pop()
            assert not read.snapshot_active(view)
            moved.append(write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "rename across the scan cursor",
                moves=(
                    write.PageMove(note, moved_note),
                    write.PageMove(source, moved_source),
                    write.PageMove(trash, moved_trash),
                ),
            )))
        return 0.0

    with monkeypatch.context() as scoped:
        scoped.setattr(semantic_contract, "_CORPUS_BUILD_BATCH_SIZE", 1)
        scoped.setattr(read.StoreSnapshot, "pages_after", observe_window)
        scoped.setattr(foreground_priority, "yield_to_foreground", move_after_window)
        build = semantic_contract.collect_store_corpus(stored)
    assert len(moved) == 1
    assert build is not None
    context = build.context
    with read.request_snapshot(stored):
        with read.snapshot(stored) as view:
            assert semantic_contract._store_census_point(build.census) == view.audit_point()
            assert context.capture_inventory.store_identity[2] == view.revision
        cold = semantic_contract._build_corpus_context_uncached(
            stored,
            candidate=None,
            relation_definitions=relation_registry.core_registry(),
            language=semantic_language_registry.core_registry(),
        )
        assert build.census == semantic_contract._corpus_census(stored)
        assert maps(vault_module.WikilinkResolver.from_entries(
            stored, (*context.resolver_entries, *context.unparsed_titles.items()),
        )) == maps(vault_module.WikilinkResolver(stored))
    assert context.as_dict() == cold.as_dict()
    assert context.identity_census == cold.identity_census
    assert context.unparsed_titles == cold.unparsed_titles
    assert context.capture_inventory == cold.capture_inventory
    assert context.identity_census.paths_by_identity[note_id] == (moved_note,)
    reference_only = context.identity_census.reference_only_entries
    assert semantic_contract.StableIdentityEntry(moved_trash, trash_id) in reference_only
    assert moved_source in context.capture_inventory.entries
    for old in (note, source, trash):
        assert old not in context.pages
        assert old not in context.unparsed_titles
        assert old not in context.capture_inventory.inputs
        assert all(entry[0] != old for entry in build.census)


def test_the_background_build_asks_for_the_state_directory_as_often_as_a_request(stored, monkeypatch):  # noqa: F811
    """Each load of the note types asks at every step, and saves wait for what the build burns beside them."""
    worker_writes(monkeypatch)
    asked, loads = [], []
    compute, load = state_paths._compute_vault_state_dir, note_types.Basis._load

    def loaded(basis):
        before = len(asked)
        load(basis)
        loads.append(len(asked) - before)

    monkeypatch.setattr(state_paths, "_compute_vault_state_dir", lambda root: (asked.append(root), compute(root))[1])
    monkeypatch.setattr(note_types.Basis, "_load", loaded)
    assert semantic_contract.collect_store_corpus(stored) is not None
    assert len(loads) >= 2 and max(loads) <= 1, loads


def test_the_builder_publishes_when_a_scan_meets_more_changed_pages_than_one_delta_holds(
    stored, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a builder that gives up its whole build when more pages changed
    during its scan than one delta holds. Under steady saves it never publishes, and every save
    on the store thread is refused. It re-reads the changed pages in rounds instead."""
    bulk = tuple(
        write.PagePut(f"{KB}/Notes/Bulk {number}.md", f"# Bulk {number}\n".encode())
        for number in range(semantic_contract._PAGE_DELTA_LIMIT + 1)
    )
    worker_writes(monkeypatch)
    committed = []

    def commit_during_the_scan():
        if not committed:
            committed.append(write.commit(writer, write.StoreChange(
                write.Origin.GOVERNED, "a bulk change during the scan", puts=bulk,
            )))
        return 0.0

    with monkeypatch.context() as scoped:
        scoped.setattr(foreground_priority, "yield_to_foreground", commit_during_the_scan)
        build = semantic_contract.collect_store_corpus(stored)

    assert committed, "no commit landed during the scan, so this proved nothing"
    assert build is not None, "the builder gave up its build"
    with read.request_snapshot(stored):
        cold = semantic_contract._build_corpus_context_uncached(
            stored,
            candidate=None,
            relation_definitions=relation_registry.core_registry(),
            language=semantic_language_registry.core_registry(),
        )
    assert build.context.as_dict() == cold.as_dict()
    assert all(put.rel in build.context.pages for put in bulk)


def project_everything(root, writer):
    """Let the projector write every page that the store holds, so that each file is current."""
    for _ in range(10):
        projector.Projector(root, run=lambda work: work(writer)).run_pass()
        with closing(connection.open_reader(connection.store_path(root))) as reader:
            if not reader.execute("SELECT path FROM store_projection_queue").fetchall():
                break


def drained_disk_resolver(root, writer):
    """A resolver over what the disk holds once the projector has written every page the store
    holds."""
    project_everything(root, writer)
    entries = []
    for path in vault_module.walk_vault_md(root):
        entries.append((vault_module.relative_posix(path, root), vault_module.WikilinkResolver.read_title(path)))
    return vault_module.WikilinkResolver.from_entries(root, entries)


def move(root, path):
    """Rename a page inside its folder; the new path."""
    new_path = f"{path.rpartition('/')[0]}/Moved Probe.md"
    commands.op_move_file(root, path, new_path)
    return new_path


def delete(root, path):
    commands.op_delete(root, path, confirm=True)


@pytest.fixture
def warm(served, writer, corpus_cache_on):  # noqa: F811
    """A vault of stored pages and the files that the store does not own, whose corpus a save has warmed."""
    grow(writer, 1, 70, on_disk=served)
    keep_file(served, f"{KB}/Records/Work/view.md", "---\ntitle: Work view\n---\n# Work view\n")
    keep_file(served, "Reference/Manual.md", "---\ntitle: The manual\n---\n# The manual\n")
    edit(served, create(served, "Warm-up"))
    return served


@pytest.mark.parametrize("switch", [False, True], ids=["switch-off", "worker-writes"])
@pytest.mark.parametrize("save", [
    pytest.param(lambda root, path: create(root, "Fresh page"), id="create"),
    pytest.param(edit, id="edit"),
    pytest.param(move, id="move"),
    pytest.param(delete, id="delete"),
])
def test_the_corpus_a_commit_advances_equals_a_build_from_nothing(
    warm, writer, monkeypatch, save, switch  # noqa: F811
):
    """Defect that this guards: a corpus that a commit moves forward by its pages drifts from the corpus of the
    vault (a page, a link, a resolver entry or an inbound list that the save changed and the move missed).
    After each kind of save, the corpus that the next reader gets, with no walk of the vault, equals the
    corpus built with the cache off. Each arm of the switch advances by its own record of the
    pages."""
    worker_writes(monkeypatch, switch)
    path = create(warm, "Probe page")
    save(warm, path)
    resident, walks = resident_build(warm, monkeypatch)
    assert walks == 0, "the next reader walked the vault, so this proved nothing about the advance"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()
    # The census that the advance leaves is the one a walk gives: a drifted entry would send the next save to a reconcile.
    advanced, structural = semantic_contract._CORPUS_CONTEXT_CACHE[semantic_contract._corpus_cache_key(warm)]
    assert advanced == semantic_contract._corpus_census(warm)
    # `as_dict` leaves out the titles that the writer's resolver adds for paths with no page state here, and the
    # context that a reader gets carries none: the resident structural context holds them.
    with monkeypatch.context() as scoped:
        scoped.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
        cold = semantic_contract._build_corpus_context_with_census(warm)[0]
    assert dict(structural.unparsed_titles) == dict(cold.unparsed_titles)


@pytest.mark.parametrize("linked", [
    pytest.param(False, id="a-part-derived"), pytest.param(True, id="every-link-derived"),
])
def test_the_corpus_that_a_wide_change_advances_equals_a_build_from_nothing(
    warm, writer, monkeypatch, linked  # noqa: F811
):
    """Defect that this guards: a reader that advances the corpus by more pages than a commit's hook derives
    keeps something from before the change. One commit moves, retitles, edits and deletes pages, while files
    that the store does not own are added, edited and removed. When every page links into the change, more
    pages than a patch takes are derived again."""
    worker_writes(monkeypatch)
    tides, others = range(semantic_contract._PAGE_DELTA_LIMIT + 6), range(100)
    hub = f"{KB}/Notes/Tide hub.md"

    def page(name, title, *targets):
        relations = "".join(f"- supports [[{target}]]\n" for target in targets)
        return write.PagePut(
            f"{KB}/Notes/{name}.md",
            f"---\ntitle: {title}\ntype: insight\nstatus: active\n---\n# {title}\n\n## Relations\n{relations}".encode(),
        )

    def beside(number):
        """What a page outside the change names: the hub in one case, else a changed page in one of ten."""
        return "Tide hub" if linked else f"Tide {number}" if number < 10 else "Note 1"

    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "the pages", puts=(
        page("Tide hub", "Tide hub"),
        *(page(f"Tide {number}", f"Tide {number}", "Tide hub") for number in tides),
        *(page(f"Buoy {number}", f"Buoy {number}", beside(number)) for number in others),
    )))
    semantic_contract.build_corpus_context(warm)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "a wide change",
        moves=(write.PageMove(hub, f"{KB}/Notes/Tide centre.md"),
               write.PageMove(f"{KB}/Notes/Tide 0.md", f"{KB}/trash/Tide 0.md")),
        deletes=(write.PageDelete(f"{KB}/Notes/Tide 1.md"),),
        puts=tuple(
            page(f"Tide {number}", f"Tide {number}" if number % 3 else f"Ebb {number}",
                 "Tide centre", f"Ebb {number - number % 3}")
            for number in tides if number > 1
        ),
    ))
    keep_file(warm, "Reference/Fresh.md", "---\ntitle: Fresh\n---\n# Fresh\n\nIt names [[Ebb 3]].\n")
    keep_file(warm, "Reference/Manual.md", "---\ntitle: The other manual\n---\n# The other manual\n")
    (warm / KB / "Records/Work/view.md").unlink()

    whole, derive = [], semantic_contract._context_from_state_map
    with monkeypatch.context() as scoped:
        scoped.setattr(
            semantic_contract, "_context_from_state_map",
            lambda *arguments, **keywords: whole.append(arguments) or derive(*arguments, **keywords),
        )
        resident, walks = resident_build(warm, monkeypatch)
        assert bool(whole) is linked, "the change took the other way to derive its links"

    assert walks == 0, "the reader walked the vault, so this proved nothing about the advance"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()
    advanced, structural = semantic_contract._CORPUS_CONTEXT_CACHE[semantic_contract._corpus_cache_key(warm)]
    assert advanced == semantic_contract._corpus_census(warm)
    with monkeypatch.context() as scoped:
        scoped.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")
        cold = semantic_contract._build_corpus_context_with_census(warm)[0]
    assert structural.pages.keys() == cold.pages.keys()
    assert len(cold.relation_facts) > len(tides), "the pages hold no relations, so their comparison proved nothing"
    assert structural.relation_facts == cold.relation_facts
    assert structural.identity_census == cold.identity_census
    assert dict(structural.unparsed_titles) == dict(cold.unparsed_titles)
    assert sorted(structural.resolver_entries) == sorted(cold.resolver_entries)
    for part in ("full_paths", "kb_stripped", "stems", "titles", "candidates_by_key"):
        assert getattr(structural, f"resolver_{part}") == getattr(cold, f"resolver_{part}"), part


def link_two_rules(root, writer):
    """A relationship-only commit: it links two rules and changes no page's bytes."""
    tide, lamp = f"{KB}/Notes/Tide rule.md", f"{KB}/Notes/Lamp rule.md"
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "Record the rules.", puts=(
        write.PagePut(tide, b"# Tide rule\n\n- [rule] Check the tide. ^tide\n"),
        write.PagePut(lamp, b"# Lamp rule\n\n- [rule] Light the lamp. ^lamp\n"),
    )))
    project_everything(root, writer)
    point, revision = audit_point(root), write_path.revision(root)
    vault_module.batch_atomic_write((), vault_root=root, _relationship_change=relationships.Change(
        actor="owner",
        identities=(relationships.UnitIdentity("tide-id", tide, "tide"),
                    relationships.UnitIdentity("lamp-id", lamp, "lamp")),
        added=(relationships.Relationship("edge-id", "tide-id", "supports", "lamp-id"),),
        reason="Link the two rules.",
    ))
    assert write_path.revision(root) > revision, "nothing committed, so this proved nothing"
    assert audit_point(root) == point, "the commit changed a page, so it was not relationship-only"
    return tide, "Tide rule"


def refresh_a_new_file(root, writer):
    """A refresh commit: a sweep finds a file that the store does not own and no event named."""
    project_everything(root, writer)
    keep_file(root, "Outside/Fresh.md", "# Fresh\n\nA page that someone added with no event.\n")
    point = audit_point(root)
    swept = importer.Importer(root, run=lambda work: work(writer)).sweep()
    assert "Outside/Fresh.md" in swept.refreshed, "the sweep refreshed nothing"
    assert audit_point(root) == point, "the sweep changed a page, so it was no refresh-only commit"
    return "Outside/Fresh.md", "Fresh"


def import_an_outside_edit(root, writer):
    """An import: a person edits a stored page's file, and the importer commits the edit."""
    project_everything(root, writer)
    path = root / ALPHA
    edited = path.read_bytes().replace(b"title: Alpha\n", b"title: Alpha as edited outside\n")
    path.write_bytes(edited)
    importer.Importer(root, run=lambda work: work(writer)).import_paths([ALPHA])
    return ALPHA, "Alpha as edited outside"


def keep_a_held_edit(root, writer):
    """A held correction: Evermatter and a person both changed a page, and the owner keeps the
    person's version."""
    mine = b"---\ntitle: Alpha as the person kept it\ntype: note\n---\n# Alpha\n\nThe edit.\n"
    held_suite.hold(root, writer, "edit", body=False, mine=mine)
    held_suite.resolve(root, writer, held.KEEP_MINE)
    return ALPHA, "Alpha as the person kept it"


@pytest.mark.parametrize("commit", [
    pytest.param(link_two_rules, id="relationship-only"),
    pytest.param(refresh_a_new_file, id="refresh-only"),
    pytest.param(import_an_outside_edit, id="import"),
    pytest.param(keep_a_held_edit, id="held-correction"),
])
def test_the_corpus_after_each_other_kind_of_commit_equals_a_build_from_nothing(
    warm, writer, monkeypatch, commit  # noqa: F811
):
    """Defect that this guards: a kind of commit that changes what the corpus reads, with no audit
    row that names the change and no walk that finds it (task 2.1). The next reader would get the
    corpus from before the commit. The S1 arm only: with the switch off the corpus keys on the
    store revision, as before the change."""
    worker_writes(monkeypatch)
    semantic_contract.build_corpus_context(warm)
    rel, title = commit(warm, writer)

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the next reader walked the vault, so this proved nothing about the key"
    assert resident.pages[rel].title == title
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()
    advanced, _structural = semantic_contract._CORPUS_CONTEXT_CACHE[
        semantic_contract._corpus_cache_key(warm)
    ]
    assert advanced == semantic_contract._corpus_census(warm)


def test_a_repeated_read_does_not_walk_the_page_list_of_the_corpus(warm, monkeypatch):  # noqa: F811
    """Each read borrows the published corpus, so its cost must not grow with the number of pages."""
    judged = []
    is_page = semantic_contract._is_page_entry
    monkeypatch.setattr(semantic_contract, "_is_page_entry", lambda entry: judged.append(entry) or is_page(entry))
    assert semantic_contract.borrow_link_snapshot(warm)[0] is not None
    judged.clear()
    assert semantic_contract.borrow_link_snapshot(warm)[0] is not None
    assert judged == []

    # The kept answer belongs to that corpus alone: the corpus that a later save publishes is lent in its turn.
    path = create(warm, "After the first read")
    assert path in semantic_contract.borrow_published_corpus(warm)._corpus.pages


@pytest.mark.parametrize("change", ["recover", "move"])
def test_a_recovery_or_a_move_derives_only_what_it_changes(warm, monkeypatch, change):  # noqa: F811
    """Defect that this guards: a writer that asks for the corpus under its own registries misses the warm one, or
    rebuilds the links of every page for its before and after views, so one page costs as much as the vault."""
    path = create(warm, "Probe page")
    if change == "recover":
        trashed = commands.op_delete(warm, path, confirm=True)["trash_path"]
    semantic_contract.build_corpus_context(warm)
    pages = len(semantic_contract.borrow_published_corpus(warm)._corpus.pages)
    enriched, whole = [], []
    enrich, derive = semantic_contract.enrich_page_state, semantic_contract._context_from_state_map
    monkeypatch.setattr(
        semantic_contract, "enrich_page_state", lambda *a, **k: enriched.append(1) or enrich(*a, **k))
    monkeypatch.setattr(
        semantic_contract, "_context_from_state_map", lambda *a, **k: whole.append(1) or derive(*a, **k))
    if change == "recover":
        commands.op_recover_from_trash(warm, trashed)
    else:
        move(warm, path)
    assert whole == []
    assert len(enriched) < pages // 2


def test_a_derivation_batch_leaves_the_resident_corpus_current(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a corpus keyed on the store revision misses after every derivation
    batch, though no page changed, so the next save walks the vault and reconciles every stored page
    on the store thread. The corpus is keyed on the audit point, which derivation never moves."""
    worker_writes(monkeypatch)
    with monkeypatch.context() as scoped:
        scoped.setattr(derivation, "drain", lambda *_arguments, **_keywords: derivation.Drained())
        create(warm, "Probe page")
    assert semantic_contract.advance_corpus_to_audit_point(warm)
    point, start = audit_point(warm), write_path.revision(warm)

    derivation.drain(warm.resolve(), writer)

    assert write_path.revision(warm) > start, "no derivation batch ran, so this proved nothing"
    assert audit_point(warm) == point
    resident, walks = resident_build(warm, monkeypatch)
    assert walks == 0, "a derivation batch sent the next reader to a walk of the vault"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_a_reader_advances_by_the_audit_log_when_no_hook_ran(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a commit whose hook has not run (its drain is behind) leaves the
    resident corpus at an older point, and a save may not reconcile on the store thread, so every
    save would be refused until the builder rebuilt the corpus. The reader advances by the pages
    that the audit log names."""
    worker_writes(monkeypatch)
    semantic_contract.build_corpus_context(warm)
    page = f"{KB}/Notes/Recorded only.md"
    with monkeypatch.context() as scoped:
        scoped.setattr(find, "on_store_commit", lambda *_arguments, **_keywords: None)
        source = b"---\ntitle: Recorded only\n---\n# Recorded only\n"
        write.commit(writer, read_write.put(page, source))

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the reader walked the vault and reconciled every stored page"
    assert resident.pages[page].title == "Recorded only"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_a_save_does_not_wait_for_a_reader_that_holds_the_resolver_lock(served, writer):  # noqa: F811
    """Defect that this guards: the commit hook waited for the resolver lock, which a whole-vault resolver
    build holds for the whole build, so the save, and each save queued behind it on the store thread, waited
    for the build. The hook leaves the resolver while another thread holds the lock, and the next reader
    gets a resolver that holds the saved page."""
    with read.request_snapshot(served):
        find.recall_resolver_snapshot(served)  # a resident resolver for the save to move
    holding, release, released = threading.Event(), threading.Event(), threading.Event()

    def build():  # a reader's whole-vault build, which holds the lock until it ends
        with find._RESOLVER_LOCK:
            holding.set()
            release.wait(10)
        released.set()

    reader = threading.Thread(target=build, daemon=True)
    reader.start()
    assert holding.wait(10)
    page = f"{KB}/Notes/Saved during a build.md"
    try:
        write.commit(writer, read_write.put(page, b"---\ntitle: Saved during a build\n---\n# Saved during a build\n"))
        assert not released.is_set(), "the save waited for the reader's resolver build"
    finally:
        release.set()
        reader.join(10)

    with read.request_snapshot(served):
        resolver = find.recall_resolver_snapshot(served)
    assert page.removesuffix(".md") in resolver.full_paths


def test_a_save_beside_a_readers_short_hold_moves_the_resolver_instead_of_leaving_a_rebuild(
    served, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: the store thread's hook skipped the resolver whenever any reader held its lock,
    even for a moment. The next reader then rebuilt the whole resolver on its own thread. A short hold ends
    within the hook's wait, so the hook moves the resolver and no reader rebuilds it."""
    from evermatter.vault import WikilinkResolver

    with read.request_snapshot(served):
        find.recall_resolver_snapshot(served)  # a resident resolver for the save to move
    builds = []
    from_entries = WikilinkResolver.from_entries.__func__

    def counted(cls, *arguments, **keywords):
        builds.append(arguments)
        return from_entries(cls, *arguments, **keywords)

    monkeypatch.setattr(WikilinkResolver, "from_entries", classmethod(counted))
    readers = []

    def short_hold(holding):  # a reader that forks the cached resolver: a hold well within the hook's wait
        with find._RESOLVER_LOCK:
            holding.set()
            time.sleep(find._STORE_HOOK_RESOLVER_WAIT_SECONDS / 5)

    advance = find._advance_recall_resolver

    def advance_beside_a_short_hold(*arguments, **keywords):  # the hold starts just as the hook runs
        holding = threading.Event()
        reader = threading.Thread(target=short_hold, args=(holding,), daemon=True)
        reader.start()
        readers.append(reader)
        assert holding.wait(10)
        return advance(*arguments, **keywords)

    monkeypatch.setattr(find, "_advance_recall_resolver", advance_beside_a_short_hold)
    page = f"{KB}/Notes/Saved beside a short hold.md"
    write.commit(writer, read_write.put(page, b"---\ntitle: Saved beside a short hold\n---\n# Saved beside a short hold\n"))
    for reader in readers:
        reader.join(10)
    assert readers, "the store thread's hook never ran, so this proved nothing"
    builds.clear()  # the save's own work may build resolvers of its own; only the read's build counts

    with read.request_snapshot(served):
        resolver = find.recall_resolver_snapshot(served)
    assert page.removesuffix(".md") in resolver.full_paths
    assert builds == [], "a reader rebuilt the whole resolver after a save that met a short hold"


@contextlib.contextmanager
def corpus_lock_held():
    """Another thread updates a corpus for the length of the block. Yields the event that its end sets."""
    holding, release, released = threading.Event(), threading.Event(), threading.Event()

    def update():  # a reader that publishes a corpus, which holds the lock until it ends
        with semantic_contract._CORPUS_CONTEXT_UPDATE_LOCK:
            holding.set()
            release.wait(10)
        released.set()

    reader = threading.Thread(target=update, daemon=True)
    reader.start()
    assert holding.wait(10)
    try:
        yield released
    finally:
        release.set()
        reader.join(10)


@pytest.mark.parametrize("switch", [True, False], ids=["worker-writes", "switch-off"])
def test_a_save_does_not_wait_for_a_thread_that_updates_the_corpus(
    warm, writer, monkeypatch, switch  # noqa: F811
):
    """Defect that this guards: the commit hook waited for the corpus lock, so the save, and each save queued
    behind it on the store thread, waited for whoever was updating the corpus. The corpus still moves with the
    save, so a consumer that only borrows it is not refused."""
    worker_writes(monkeypatch, switch)
    semantic_contract.build_corpus_context(warm)
    page = f"{KB}/Notes/Saved during an update.md"
    with corpus_lock_held() as released:
        write.commit(writer, read_write.put(page, b"---\ntitle: Saved during an update\n---\n# Saved\n"))
        assert not released.is_set(), "the save waited for the thread that held the corpus lock"
        assert semantic_contract.borrow_published_corpus(warm)._corpus.pages[page].title == "Saved during an update"

    resident = semantic_contract.build_corpus_context(warm)
    assert resident.pages[page].title == "Saved during an update"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_a_worker_promoted_from_standby_looks_names_up_without_the_corpus_lock(warm):
    """Defect that this guards: a standby's warm-up leaves a live file registry, so once promoted, each lookup on
    the store thread waited for whoever was updating the corpus, and the saves queued behind it waited too."""
    semantic_contract.build_corpus_context(warm)
    freshness.rebaseline(warm)  # as `service_standby.warm` does
    assert freshness.is_live(warm, "vault")
    with corpus_lock_held() as released:
        semantic_contract.current_reference_identity_snapshot(warm)
        semantic_contract.current_writer_resolver_entries(warm)
        assert not released.is_set(), "a lookup waited for the thread that held the corpus lock"


SAVED_MEANWHILE = f"{KB}/Notes/Saved meanwhile.md"


def save_meanwhile(writer, outside=None):
    """Commit a page, with the refresh of ``outside``, a file that the store does not own and that changed just before."""
    change = read_write.put(SAVED_MEANWHILE, b"# Saved meanwhile\n")
    if outside is not None:
        outside.write_text("# Changed meanwhile\n", encoding="utf-8")
        change = dataclasses.replace(change, refresh=(f"{outside.parent.name}/{outside.name}",))
    write.commit(writer, change)


def read_beside_a_save(monkeypatch, writer, reads, name, *, outside=None):
    """What ``reads`` answers on another thread when a save commits as its first call of ``semantic_contract.name`` ends."""
    real, reached, saved, got = getattr(semantic_contract, name), threading.Event(), threading.Event(), []

    def overlapped(*arguments, **keywords):
        answer = real(*arguments, **keywords)
        if threading.current_thread() is reader and not reached.is_set():
            reached.set()
            saved.wait(10)  # bounded: a save that waits for this reader must fail its test, not hang it
        return answer

    monkeypatch.setattr(semantic_contract, name, overlapped)
    reader = threading.Thread(target=lambda: got.append(reads()), daemon=True)
    reader.start()
    assert reached.wait(60)
    save_meanwhile(writer, outside)
    saved.set()
    reader.join(60)
    return got[0]


@pytest.mark.parametrize("switch", [True, False], ids=["worker-writes", "switch-off"])
def test_a_reader_pinned_before_a_save_leaves_the_newer_corpus(warm, writer, monkeypatch, switch):  # noqa: F811
    """Defect that this guards: a request that reads the store as it was before a save builds its corpus from
    that older state and caches it over the corpus that the save moved, so each borrower loses the page."""
    worker_writes(monkeypatch, switch)
    semantic_contract.build_corpus_context(warm)
    pinned, saved, got = threading.Event(), threading.Event(), []

    def read_late():
        with read.request_snapshot(warm):
            pinned.set()
            saved.wait(30)
            got.append(semantic_contract.build_corpus_context(warm))

    reader = threading.Thread(target=read_late, daemon=True)
    reader.start()
    assert pinned.wait(30)
    save_meanwhile(writer)
    saved.set()
    reader.join(60)

    assert SAVED_MEANWHILE not in got[0].pages, "the request was not pinned before the save"
    assert SAVED_MEANWHILE in semantic_contract.borrow_published_corpus(warm)._corpus.pages


@pytest.mark.parametrize("switch", [True, False], ids=["worker-writes", "switch-off"])
@pytest.mark.parametrize("step", ["_reconcile_markdown_delta", "_deferred_corpus_census"], ids=["deriving", "confirming"])
def test_a_reader_gets_each_outside_file_that_its_walk_saw(warm, writer, monkeypatch, switch, step):  # noqa: F811
    """Defect that this guards: a save replaces the corpus while a reader takes in a large outside change. The
    reader then answers from the save's corpus, which lacks every one of those files."""
    worker_writes(monkeypatch, switch)
    semantic_contract.build_corpus_context(warm)
    outside = {f"Reference/Bulk {number}.md" for number in range(semantic_contract._PAGE_DELTA_LIMIT + 5)}
    for page in outside:
        keep_file(warm, page)

    answer = read_beside_a_save(monkeypatch, writer, lambda: semantic_contract.build_corpus_context(warm), step)
    assert outside <= set(answer.pages)


def test_a_whole_build_outlives_a_save_during_its_last_census(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a save replaces the old corpus while a whole build confirms itself. The build is
    then dropped, and the next reader reads every page again."""
    worker_writes(monkeypatch)
    os.chmod(warm / "Reference/Manual.md", 0o644)  # whatever the umask gave it
    semantic_contract.build_corpus_context(warm)
    os.chmod(warm / "Reference/Manual.md", 0o600)  # a mode change is no page delta, so the next reader builds
    builds, build = [], semantic_contract._build_corpus_context_uncached
    monkeypatch.setattr(
        semantic_contract, "_build_corpus_context_uncached",
        lambda *arguments, **keywords: builds.append(arguments) or build(*arguments, **keywords),
    )
    read_beside_a_save(
        monkeypatch, writer, lambda: semantic_contract.build_corpus_context(warm), "_deferred_corpus_census"
    )
    assert len(builds) == 1

    semantic_contract.build_corpus_context(warm)
    assert len(builds) == 1


@pytest.mark.parametrize(("build", "step"), [
    (semantic_contract.publish_store_corpus, "collect_store_corpus"),
    (semantic_contract.build_corpus_context, "_deferred_corpus_census"),
], ids=["builder", "reader"])
def test_the_first_corpus_holds_what_committed_while_it_was_built(warm, writer, monkeypatch, build, step):  # noqa: F811
    """Defect that this guards: a commit's hook finds no corpus to move while the first one is built. The build
    then publishes without the commit's pages, and no later hook names a file that the store does not own."""
    worker_writes(monkeypatch)
    semantic_contract.reset_corpus_context_cache()
    outside = "Reference/Changed meanwhile.md"
    read_beside_a_save(monkeypatch, writer, lambda: build(warm), step, outside=warm / outside)

    assert {SAVED_MEANWHILE, outside} <= set(semantic_contract.borrow_published_corpus(warm)._corpus.pages)


def test_a_build_answers_when_its_catch_up_runs_out_of_budget(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a whole build spends most of a read's budget, and the advance after it spends the
    rest. The read then fails although its corpus is complete."""
    worker_writes(monkeypatch)
    semantic_contract.reset_corpus_context_cache()

    def spent(*_arguments):
        raise request_budget.ReadBudgetExhausted()

    monkeypatch.setattr(semantic_contract, "_moved_unowned_pages", spent)
    assert "Reference/Manual.md" in semantic_contract.build_corpus_context(warm).pages


@pytest.mark.parametrize("switch", [True, False], ids=["worker-writes", "switch-off"])
def test_a_save_whose_corpus_another_thread_replaces_still_moves_it(warm, writer, monkeypatch, switch):  # noqa: F811
    """Defect that this guards: another thread publishes a corpus while the hook derives the save's pages, and
    the hook gives up. No audit row names a file that the store does not own, so nothing would add it later."""
    worker_writes(monkeypatch, switch)
    semantic_contract.build_corpus_context(warm)
    key = semantic_contract._corpus_cache_key(warm)
    page, outside = f"{KB}/Notes/Raced save.md", "Reference/Raced reference.md"
    keep_file(warm, outside)
    derive, replaced = semantic_contract._reconcile_markdown_delta, []

    def raced(*arguments, **keywords):
        context = derive(*arguments, **keywords)
        if not replaced:
            with semantic_contract._CORPUS_CONTEXT_CACHE_LOCK:
                census, published = semantic_contract._CORPUS_CONTEXT_CACHE[key]
                semantic_contract._CORPUS_CONTEXT_CACHE[key] = (census, published)
            replaced.append(True)
        return context

    monkeypatch.setattr(semantic_contract, "_reconcile_markdown_delta", raced)
    change = read_write.put(page, b"---\ntitle: Raced save\n---\n# Raced\n")
    write.commit(writer, dataclasses.replace(change, refresh=(outside,)))

    assert replaced
    assert {page, outside} <= set(semantic_contract.borrow_published_corpus(warm)._corpus.pages)


@pytest.mark.parametrize("switch", [True, False], ids=["worker-writes", "switch-off"])
def test_a_commit_that_this_process_never_saw_is_not_served_stale(
    warm, writer, monkeypatch, switch  # noqa: F811
):
    """Defect that this guards: another lease holder or an older release commits a page, and no
    hook of this process runs. A key that only this release's commits move would stand still, so
    the next reader would get the page as it was before that commit. The commit writes its audit
    row as every store commit does, at the row level shown here. Each arm of the switch keys the
    corpus its own way, so each arm is proved."""
    worker_writes(monkeypatch, switch)
    rel = f"{KB}/Notes/Committed elsewhere.md"
    write.commit(writer, read_write.put(rel, b"---\ntitle: Before\n---\n# Before\n"))
    assert semantic_contract.build_corpus_context(warm).pages[rel].title == "Before"
    body = b"---\ntitle: After\n---\n# After\n"
    digest = hashlib.sha256(body).hexdigest()
    with writer.handle.transaction() as tx:
        (revision,) = tx.execute("SELECT revision + 1 FROM store_mode").fetchone()
        tx.execute(
            "UPDATE store_pages SET body = ?, sha256 = ?, size = ?, frontmatter_json = ?, "
            "revision = ? WHERE path = ?",
            (body, digest, len(body), write.frontmatter_json(body), revision, rel),
        )
        tx.execute(
            "INSERT INTO store_audit(revision, path, operation, origin, sha256, reason, at) "
            "VALUES (?, ?, 'write', ?, ?, 'another writer', ?)",
            (revision, rel, write.Origin.GOVERNED.value, digest, write.timestamp()),
        )
        tx.execute("UPDATE store_mode SET revision = ?", (revision,))

    resident = semantic_contract.build_corpus_context(warm)

    assert resident.pages[rel].title == "After", "the reader got the page from before the commit"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_an_import_of_many_attachments_leaves_the_corpus_to_advance(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a commit's binaries counted toward the page limit, so an import of
    more attachments than the limit sent the next reader to a rebuild, though no page changed."""
    worker_writes(monkeypatch)
    semantic_contract.build_corpus_context(warm)
    attachments = []
    for number in range(semantic_contract._PAGE_DELTA_LIMIT + 1):
        rel = f"{KB}/Notes/Attachments/scan-{number}.bin"
        data = number.to_bytes(2, "big")
        (warm / rel).parent.mkdir(parents=True, exist_ok=True)
        (warm / rel).write_bytes(data)
        attachments.append(write.BinaryRecord(rel, hashlib.sha256(data).hexdigest(), len(data)))
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "an import of attachments", binaries=tuple(attachments),
    ))

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the reader walked the vault and reconciled every stored page"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_a_folder_trash_of_pages_within_the_limit_leaves_the_corpus_to_advance(
    warm, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a folder that a trash vacates counted toward the page limit, so a
    trash of half the limit's pages, each counted at both its paths, sent the next reader to a
    rebuild."""
    worker_writes(monkeypatch)
    folder = f"{KB}/Notes/Batch"
    pages = semantic_contract._PAGE_DELTA_LIMIT // 2
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "a folder of pages", puts=tuple(
        write.PagePut(f"{folder}/Page {number}.md", f"# Page {number}\n".encode())
        for number in range(pages)
    )))
    semantic_contract.build_corpus_context(warm)
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "trash the folder",
        moves=tuple(
            write.PageMove(f"{folder}/Page {number}.md", f"{KB}/trash/Batch/Page {number}.md")
            for number in range(pages)
        ),
        vacated_folders=(folder,),
    ))

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the reader walked the vault and reconciled every stored page"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_a_rollback_and_a_new_migration_never_serve_the_pages_from_before_them(
    stored, tmp_path, corpus_cache_on, monkeypatch  # noqa: F811
):
    """Defect that this guards: a process holds a corpus while the vault rolls back to files, a
    file changes, and the vault migrates again. A key that the rollback and the migration leave
    where it was would serve the pages from before them."""
    worker_writes(monkeypatch)
    before = semantic_contract.build_corpus_context(stored)
    assert ALPHA in before.pages
    assert rollback_apply(stored, tmp_path / "export") == 0
    (stored / ALPHA).write_text(
        "---\ntitle: Alpha after the rollback\n---\n# Alpha after the rollback\n",
        encoding="utf-8",
    )
    build_indexes(stored)
    assert migrate_apply(stored) == 0

    resident = semantic_contract.build_corpus_context(stored)

    assert resident.pages[ALPHA].title == "Alpha after the rollback"
    assert resident.as_dict() == full_build(stored, monkeypatch).as_dict()


def test_a_store_vaults_corpus_miss_names_the_store_proof_that_failed(warm, writer, monkeypatch):  # noqa: F811
    """Defect that this guards: a store-mode vault never feeds the freshness registry, so every
    corpus miss was logged as `registry_not_live`, and a cold cache, an unadvanced commit and an
    outside edit read alike. The labels are the S1 arm's."""
    worker_writes(monkeypatch)

    def reason():
        return semantic_contract._event_miss_reason(
            warm,
            semantic_contract._corpus_cache_key(warm),
            freshness.consumer_checkpoint(warm, "vault"),
            relation_registry.core_registry(),
            semantic_language_registry.core_registry(),
        )

    semantic_contract.reset_corpus_context_cache()
    assert reason() == "cache_cold"
    semantic_contract.build_corpus_context(warm)
    with monkeypatch.context() as scoped:
        scoped.setattr(find, "on_store_commit", lambda *_arguments, **_keywords: None)
        write.commit(writer, read_write.put(f"{KB}/Notes/Unadvanced.md", b"# Unadvanced\n"))
    assert reason() == "store_changed"
    semantic_contract.build_corpus_context(warm)
    renamed = "---\ntitle: The renamed handbook\n---\n# The renamed handbook\n"
    keep_file(warm, "Reference/Manual.md", renamed)
    assert reason() == "unowned_files_changed"


def test_a_reader_patches_an_outside_edit_to_a_file_the_store_does_not_own(warm, monkeypatch):  # noqa: F811
    """Defect that this guards: an outside edit to a file that the store does not own, which no
    commit names yet, fails the disk proof; a save may not reconcile on the store thread, so every
    save would be refused until the builder rebuilt the corpus. The reader patches the file by the
    page delta."""
    worker_writes(monkeypatch)
    semantic_contract.build_corpus_context(warm)
    page = "Reference/Manual.md"
    keep_file(warm, page, "---\ntitle: The renamed handbook\n---\n# The renamed handbook\n")

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the reader walked the vault and reconciled every stored page"
    assert resident.pages[page].title == "The renamed handbook"
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_the_builder_publishes_when_a_file_the_store_does_not_own_changes_during_its_build(
    warm, monkeypatch, change  # noqa: F811
):
    """Defect that this guards: a builder that gives up its whole build when a file that the store
    does not own changes after its walk. The drill's script edits such a file, so the builder might
    never publish while every refused save wakes another build. The builder publishes, and the
    next reader patches the file as it patches any outside edit. A deleted Knowledge Base file
    takes the identity read's branch, an edited loose file the other."""
    worker_writes(monkeypatch)
    manual, view = "Reference/Manual.md", f"{KB}/Records/Work/view.md"
    walk = semantic_contract._disk_page_census
    changed = []

    def walk_then_change(root):
        walked = walk(root)
        if not changed:
            changed.append(change)
            if change == "edit":
                revised = "---\ntitle: The revised manual\n---\n# The revised manual\n"
                keep_file(warm, manual, revised)
            else:
                (warm / view).unlink()
        return walked

    with monkeypatch.context() as scoped:
        scoped.setattr(semantic_contract, "_disk_page_census", walk_then_change)
        published = semantic_contract.publish_store_corpus(warm)
    assert changed, "no file changed during the build, so this proved nothing"
    assert published, "the builder gave up its build"

    resident, walks = resident_build(warm, monkeypatch)

    assert walks == 0, "the reader rebuilt the corpus instead of patching the file"
    if change == "edit":
        assert resident.pages[manual].title == "The revised manual"
    else:
        assert view not in resident.pages
    assert resident.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_the_writers_resolver_equals_one_built_from_the_store_and_one_from_the_drained_disk(
    warm, writer, monkeypatch,  # noqa: F811
):
    """Defect that this guards: a writer's resolver taken from the resident corpus that misses a page that the
    store does not own (a Records view, a reference page), or holds a title that is not the page's, so that a new
    page's links resolve differently from file mode. It equals the resolver that the store and the disk's
    other files build, and the resolver over the disk after the projector has written every stored page."""
    path = create(warm, "Probe page")
    move(warm, path)
    edit(warm, create(warm, "Second probe"))
    resident = semantic_contract.current_store_writer_resolver(warm)
    assert resident is not None
    from_store = vault_module.WikilinkResolver(warm)
    kept = {f"{KB}/Records/Work/view", "Reference/Manual"}
    assert kept <= resident.full_paths, kept - resident.full_paths
    assert maps(resident) == maps(from_store)
    assert maps(resident) == maps(drained_disk_resolver(warm, writer))


def count_resolver_builds(monkeypatch):
    """Every ``WikilinkResolver`` built from the vault's pages, as a list that grows with each."""
    builds = []
    build = vault_module.WikilinkResolver._build

    def counting(self):
        builds.append(self.vault_root)
        build(self)

    monkeypatch.setattr(vault_module.WikilinkResolver, "_build", counting)
    return builds


@pytest.mark.parametrize("batch", [False, True], ids=["after-a-commit", "after-a-registry-batch"])
def test_a_save_that_names_its_page_by_title_reads_no_page_of_the_vault(
    warm, writer, monkeypatch, batch  # noqa: F811
):
    """Defect that this guards: the title lookup of a save used the shared resolver, which is keyed on the store
    revision that every commit and every registry batch moves, so each title-named save read all the pages of
    the vault again on the one store thread. The resident corpus that the last
    commit advanced answers it."""
    worker_writes(monkeypatch)
    if batch:
        # A registry change starts a pass; the next save settles the corpus again, and a batch follows it.
        write.commit(writer, read_write.put(f"{KB}/_Schema/traversal-profiles.yaml", b"profiles: {}\n"))
        project_everything(warm, writer)
    path = create(warm, "Probe page")
    if batch:
        before = write_path.revision(warm)
        assert rederive.settle(warm, writer) == rederive.ADVANCED
        assert write_path.revision(warm) > before, "no registry batch ran, so this proved nothing"
    builds = count_resolver_builds(monkeypatch)

    result = commands.op_observe_memory(
        warm, "Probe page", category="finding", content="The title named the page the save made.",
        relation_disposition="reviewed_none", relation_review_reason="a page of the write-cost test",
    )

    assert result["path"] == path
    assert builds == [], "the save read every page of the vault to find the page its title names"


def test_a_read_under_a_request_budget_finds_its_page_by_title_in_the_resident_corpus(
    warm, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a request may not build the title resolver, so a title read that skipped the
    resident corpus would answer every title in a store vault with a retry, or build from every page again."""
    worker_writes(monkeypatch)
    path = create(warm, "Probe page")
    builds = count_resolver_builds(monkeypatch)
    token = request_budget.set_current(
        request_budget.RequestBudget(seconds=request_budget.MCP_REQUEST_BUDGET_SECONDS)
    )
    try:
        read = commands.op_read_memory(warm, path="Probe page")
    finally:
        request_budget.reset_current(token)

    assert read["path"] == path
    assert builds == [], "the read built the title resolver inside its request"


def test_an_edit_after_a_new_file_the_store_does_not_own_reads_no_page_of_the_vault(
    warm, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: a file that the store does not own, written after the corpus was warmed,
    failed the writer's disk proof, so the next edit rebuilt the writer's resolver from every stored page
    on the store thread. The resident corpus advances by that file instead. The edit's link to the file
    and the file's link to a stored page resolve as a build from nothing resolves them."""
    worker_writes(monkeypatch)
    path = create(warm, "Probe page")
    atlas = "Reference/Tide Atlas.md"
    keep_file(warm, atlas, "---\ntitle: The tide atlas\n---\n# The tide atlas\n\nIt charts [[Probe page]].\n")
    builds = count_resolver_builds(monkeypatch)

    commands.op_edit_memory(
        warm, path=path, why="cite the atlas",
        operation={
            "kind": "replace_string", "old_string": "Revision 0",
            "new_string": "Revision 1, charted in [[The tide atlas]],",
        },
    )

    assert builds == [], "the edit rebuilt the writer's resolver from every page of the vault"
    with read.snapshot(warm) as view:
        assert "[[Reference/Tide Atlas" in view.page(path).body.decode()
    resident = semantic_contract.current_store_writer_resolver(warm)
    assert resident is not None, "the corpus did not stay resident"
    assert maps(resident) == maps(vault_module.WikilinkResolver(warm))
    assert vault_module.normalize_wikilink("Probe page", warm, resolver=resident)[0] == path.removesuffix(".md")
    context, walks = resident_build(warm, monkeypatch)
    assert walks == 0, "the reader walked the vault, so the advance left the corpus behind"
    assert context.pages[atlas].title == "The tide atlas"
    assert context.as_dict() == full_build(warm, monkeypatch).as_dict()


def test_the_writers_shared_resolver_after_a_commit_reads_no_page_of_the_vault(
    warm, writer, monkeypatch  # noqa: F811
):
    """Defect that this guards: the writer's shared resolver is keyed on the store revision that every commit
    moves, so after every save its next caller (a writer, or the query-resolver warm-up beside requests) read
    every page of the vault again. It now takes the resident corpus's maps, which equal a build from the store."""
    worker_writes(monkeypatch)
    first = create(warm, "Probe page")
    find.shared_resolver(warm)
    builds = count_resolver_builds(monkeypatch)

    second = create(warm, "Second probe")
    edit(warm, first)
    move(warm, second)
    shared = find.shared_resolver(warm)

    assert builds == [], "a commit left the writer's resolver to a whole-vault rebuild"
    built = vault_module.WikilinkResolver(warm)
    assert maps(shared) == maps(built)
    assert shared.link_index == built.link_index


def twin_pages(writer):
    """Two pages that share one title."""
    for folder in ("Notes", "Insights"):
        write.commit(writer, read_write.put(
            f"{KB}/{folder}/Twin {folder}.md", b"---\ntitle: Twin\n---\n# Twin\n"
        ))


@pytest.mark.parametrize("case", ["created", "moved", "ambiguous", "unknown"])
def test_a_title_resolves_through_the_resident_corpus_as_through_a_build_from_the_store(
    warm, writer, monkeypatch, case  # noqa: F811
):
    """Defect that this guards: a resident corpus that lags the last commit resolves a title to the wrong page
    or none, or tells two pages of one title apart as one. Each outcome equals the one a resolver built from the
    store's pages gives: the page that the last save made, the page that a moved stem leads to (in a read),
    the refusal that names both twins, and the title that names nothing."""
    worker_writes(monkeypatch)
    monkeypatch.setattr(writer_lease, "invocation_reads", lambda: case == "moved")
    title = {"created": "Probe page", "moved": "Probe page", "ambiguous": "Twin", "unknown": "No such page"}[case]
    path = create(warm, "Probe page")
    if case == "moved":
        path = move(warm, path)
    if case == "ambiguous":
        twin_pages(writer)
    assert semantic_contract.current_store_writer_resolver(warm) is not None, "the corpus was not resident"
    from_store = vault_module.WikilinkResolver(warm)

    def resolve(resolver_for):
        try:
            return page_names.resolve_page(warm, title, resolver_for=resolver_for)
        except OpError as refusal:
            return refusal.code, refusal.message, refusal.details

    builds = count_resolver_builds(monkeypatch)
    resident = resolve(None)

    assert builds == []
    assert resident == resolve(lambda: from_store)
    expected = {"created": path, "moved": path, "unknown": title}
    if case in expected:
        assert resident == expected[case]
    else:
        assert resident[0] == "AMBIGUOUS_REFERENCE"


def test_the_catalogue_resolver_a_commit_leaves_equals_one_built_from_the_catalogue_rows(warm, writer):  # noqa: F811
    """Defect that this guards: the next commit derives its links with a resolver that the last commit carried
    forward, which would resolve a link differently from one built over the catalogue if a delta were missed."""
    delete(warm, move(warm, create(warm, "Probe page")))
    edit(warm, create(warm, "Second probe"))
    with read.snapshot(warm) as view:
        held = resident_catalogue.held(warm, read.vault_triple(view.connection, view.revision))
    assert held is not None, "the last commit left no catalogue resolver at the store's triple"
    rows, resolver = held
    with closing(connection.open_reader(connection.store_path(warm), governed=False)) as reader:
        assert rows == dict(reader.execute("SELECT path, title FROM pages WHERE in_vault = 1").fetchall())
    assert maps(resolver) == maps(vault_module.WikilinkResolver.from_entries(warm, rows.items()))


def keep_unreadable_files(root):
    """Two Markdown files outside the Knowledge Base that a corpus build cannot parse: one that is not
    UTF-8 text and one that the process cannot read. The locked file's path, whose mode the caller restores."""
    (root / "Reference" / "Latin.md").write_bytes(b"---\ntitle: Caf\xe9 notes\n---\n# Caf\xe9\n")
    locked = keep_file(root, "Reference/Locked.md", "---\ntitle: Locked\n---\n# Locked\n")
    locked.chmod(0)
    return locked


def put_trashed_page(writer, title):
    """A stored page in a Knowledge Base folder that the identity walk prunes."""
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "a page in the trash",
        puts=(write.PagePut(f"{KB}/trash/Old note.md", f"---\ntitle: {title}\n---\n# {title}\n".encode()),),
    ))


def test_the_writers_resolver_indexes_every_path_that_a_build_from_the_disk_does(warm, writer):  # noqa: F811
    """Defect that this guards: a writer's resolver that leaves out a Markdown path that the corpus build does not
    parse (a file that is not UTF-8 text, a file that the process cannot read, a stored page in the trash folder).
    A link to it then resolves differently from a build over the disk. It equals one, from a cold build and from a
    corpus that later commits moved forward."""
    locked = keep_unreadable_files(warm)
    try:
        put_trashed_page(writer, "Old note")
        semantic_contract.reset_corpus_context_cache()
        edit(warm, create(warm, "Rewarm"))
        semantic_contract.build_corpus_context(warm)
        resident = semantic_contract.current_store_writer_resolver(warm)
        assert resident is not None
        assert {"Reference/Latin", "Reference/Locked", f"{KB}/trash/Old note"} <= resident.full_paths
        assert maps(resident) == maps(vault_module.WikilinkResolver(warm))
        # The commit moves the corpus forward: the page's new title, and a second page in the trash.
        put_trashed_page(writer, "Old note, retitled")
        edit(warm, create(warm, "Another save"))
        moved = semantic_contract.current_store_writer_resolver(warm)
        assert moved is not None
        assert "old note, retitled" in moved.titles
        assert maps(moved) == maps(vault_module.WikilinkResolver(warm))
        # A governed delete moves the page into a folder that no build over the disk indexes.
        delete(warm, create(warm, "Lighthouse ledger"))
        deleted = semantic_contract.current_store_writer_resolver(warm)
        assert deleted is not None
        assert maps(deleted) == maps(vault_module.WikilinkResolver(warm))
    finally:
        locked.chmod(0o644)


def test_a_link_to_a_file_that_cannot_be_parsed_is_stored_as_a_build_over_the_disk_stores_it(warm, monkeypatch):  # noqa: F811
    """Defect that this guards: a remembered page whose link to a file outside the Knowledge Base is stored short
    (``[[Latin]]``) with an unresolved-link warning, because the writer's resolver left that file out, where a
    build over the disk stores the full path and warns of nothing. The saved page and its warnings are the same."""
    (warm / "Reference" / "Latin.md").write_bytes(b"---\ntitle: Caf\xe9 notes\n---\n# Caf\xe9\n")
    semantic_contract.reset_corpus_context_cache()
    edit(warm, create(warm, "Rewarm"))
    semantic_contract.build_corpus_context(warm)

    def remember(title):
        saved = commands.op_remember(
            warm, title=title, summary="A page that links the old file.",
            content="## Observations\n\n- [finding] See [[Latin]] for the old notes.\n",
            relation_disposition="reviewed_none", relation_review_reason="a link under test",
        )
        with read.snapshot(warm) as view:
            body = view.page(saved["path"]).body.decode()
        return [line for line in body.splitlines() if "Latin" in line], saved.get("warnings")

    resident = remember("Resident linker")
    with monkeypatch.context() as scoped:
        scoped.setattr(semantic_contract, "current_store_writer_resolver", lambda _root: None)
        from_disk = remember("Disk linker")
    assert resident == from_disk
    assert any("[[Reference/Latin]]" in line for line in resident[0]), resident


def add_page(beside, mode):
    """A new Markdown page next to ``beside``, with the given permission bits."""
    added = beside.with_name("Added.md")
    added.write_bytes(b"---\ntitle: A later page\n---\n# A later page\n")
    added.chmod(mode)
    return added


def resolver_follows_the_disk_across(root, change):
    """Warm the corpus, apply ``change``, and check that the writer's resolver equals a build over the disk, before
    and after the next build of the corpus."""
    semantic_contract.reset_corpus_context_cache()
    edit(root, create(root, "Rewarm"))
    semantic_contract.build_corpus_context(root)
    before = semantic_contract.current_store_writer_resolver(root)
    assert before is not None, "the resident route was not live, so this proved nothing about its proof"
    assert maps(before) == maps(vault_module.WikilinkResolver(root))
    change()
    assert maps(find.writer_resolver_snapshot(root)) == maps(vault_module.WikilinkResolver(root))
    # The build that the save runs next reconciles the corpus with the change; the resolver that it leaves
    # resident for the save after it is the disk's too.
    semantic_contract.build_corpus_context(root)
    assert maps(find.writer_resolver_snapshot(root)) == maps(vault_module.WikilinkResolver(root))


def swap_for_a_link_to_a_copy(path):
    """Replace a file with a symbolic link to a copy that has the same size, mtime and mode."""
    copy = path.with_suffix(".bin")
    shutil.copy2(path, copy)
    path.unlink()
    path.symlink_to(copy)


def swap_the_folder_for_a_link_to_a_copy(path):
    """Replace a page's folder with a symbolic link to a copy that the walks never enter, with the same file stats."""
    copy = path.parents[2] / ".obsidian" / path.parent.name
    shutil.copytree(path.parent, copy)
    shutil.rmtree(path.parent)
    path.parent.symlink_to(copy, target_is_directory=True)


@pytest.mark.parametrize(("rel", "mode_before", "change"), [
    pytest.param("Reference/Readable.md", 0o644, lambda path: path.chmod(0), id="a-page-the-process-can-no-longer-read"),
    pytest.param("Reference/Locked.md", 0, lambda path: path.chmod(0o644), id="a-page-the-process-can-read-again"),
    pytest.param("Reference/Manual.md", 0o644, lambda path: os.link(path, path.with_suffix(".bin")), id="a-page-that-gains-a-second-link"),
    pytest.param("Reference/Template.bin", 0o644, lambda path: os.link(path, path.with_name("Added.md")), id="a-new-page-that-is-a-second-link"),
    pytest.param("Reference/Seed.md", 0o644, lambda path: add_page(path, mode=0), id="a-new-page-the-process-cannot-read"),
    pytest.param("Reference/Manual.md", 0o644, swap_for_a_link_to_a_copy, id="a-page-replaced-by-a-link-to-a-copy"),
    pytest.param("Reference/Folder/Manual.md", 0o644, swap_the_folder_for_a_link_to_a_copy, id="a-folder-replaced-by-a-link-to-a-copy"),
])
def test_a_change_to_a_files_mode_or_links_reaches_the_writers_resolver(warm, rel, mode_before, change):  # noqa: F811
    """Defect that this guards: a resident proof that compares the size and mtime of the files and so misses a
    change that neither moves (a page's permissions, a second hard link, or a symbolic link to a copy with the
    same stats, for the page or its folder) but that decides whether a build over the disk reads its title or
    indexes it at all, and the same for a new path that the walk leaves out (a second link) or reads as a
    title-less path (one the process cannot read), which the corpus's page delta must judge as the walk does.
    After each change, with no commit and no event, the writer's resolver equals a build over the disk, before
    and after the next build of the corpus."""
    path = keep_file(warm, rel, "---\ntitle: Distinctive Manual\n---\n# Manual\n")
    path.chmod(mode_before)
    try:
        resolver_follows_the_disk_across(warm, lambda: change(path))
    finally:
        path.chmod(0o644)


class ListedWithAttributes:
    """A directory entry as Windows lists it: ``stat(follow_symlinks=False)`` carries ``st_file_attributes``, with the
    reparse bit set for a path in ``reparse`` (a junction is listed as a folder, and ``is_symlink()`` is false)."""

    def __init__(self, entry, reparse):
        self._entry = entry
        self._reparse = reparse

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def stat(self, **kwargs):
        info = self._entry.stat(**kwargs)
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        marked = stat.FILE_ATTRIBUTE_REPARSE_POINT if self._entry.path in self._reparse else 0
        return types.SimpleNamespace(**{**fields, "st_file_attributes": marked})


class ListingWithAttributes:
    """A folder's listing as Windows gives it, of ``ListedWithAttributes`` entries. Like ``os.scandir``, it is read
    as it is or in a ``with`` block, which closes it."""

    def __init__(self, directory, reparse):
        self._listing = os.scandir(directory)
        self._reparse = reparse

    def __iter__(self):
        return (ListedWithAttributes(entry, self._reparse) for entry in self._listing)

    def __enter__(self):
        return self

    def __exit__(self, *_exception):
        self._listing.close()


def test_a_folder_replaced_by_a_junction_reaches_the_writers_resolver(warm, monkeypatch):  # noqa: F811
    """Defect that this guards: a census that enters a Windows junction, which the vault walk leaves out as a
    reparse point, so that a folder replaced by a junction to a copy with the same file stats leaves the census
    equal and the writer's resolver keeps a page that a build over the disk excludes. No Windows host runs this:
    the Windows observations are modelled at the API boundary (a listing whose stats carry ``st_file_attributes``
    and the ``lstat`` that the walk takes), with the folder marked as a reparse point after the corpus is warm."""
    folder = keep_file(warm, "Reference/Folder/Manual.md", "---\ntitle: Distinctive Manual\n---\n# Manual\n").parent
    junctions = set()
    listing = types.SimpleNamespace(**{name: getattr(os, name) for name in dir(os) if not name.startswith("__")})
    listing.stat_result = types.SimpleNamespace(st_file_attributes=0)
    listing.scandir = lambda directory: ListingWithAttributes(directory, junctions)
    monkeypatch.setattr(semantic_contract, "os", listing)
    path_lstat, os_lstat = Path.lstat, os.lstat

    def marked(path, info):
        if os.fspath(path) not in junctions:
            return info
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        return types.SimpleNamespace(**{**fields, "st_file_attributes": stat.FILE_ATTRIBUTE_REPARSE_POINT})

    # The shared corpus walker takes `os.lstat`; other readers take `Path.lstat`, which no longer calls it.
    monkeypatch.setattr(Path, "lstat", lambda self, *args, **kwargs: marked(self, path_lstat(self, *args, **kwargs)))
    monkeypatch.setattr(os, "lstat", lambda path, *args, **kwargs: marked(path, os_lstat(path, *args, **kwargs)))
    # The shared corpus walker lists in `find_corpus`, and the page census judges a listed folder by its listing.
    listing.lstat = os.lstat
    monkeypatch.setattr(find_corpus, "os", listing)
    resolver_follows_the_disk_across(warm, lambda: junctions.add(str(folder)))
    assert "Reference/Folder/Manual" not in vault_module.WikilinkResolver(warm).full_paths, "the walk left the junction out"


@pytest.mark.parametrize("imported", [True, False], ids=["importer-refresh-commit", "no-commit-yet"])
def test_an_outside_edit_to_a_file_the_store_does_not_own_reaches_the_corpus_while_the_registry_is_live(  # noqa: F811
    warm, writer, monkeypatch, imported,
):
    """Defect that this guards: a managed runtime's warm-up seeds the freshness registry and a store-mode watcher
    never feeds it, so a corpus whose event caption survived a commit read as current for ever: an outside edit to
    a file that the store does not own (a reference page) was never seen again. The build after the importer's
    commit, and a governed create and edit after that, serve the file's new title, as a build from nothing does."""
    assert all(freshness.rebaseline(warm).values())
    semantic_contract.reset_corpus_context_cache()
    semantic_contract.build_corpus_context(warm)  # the warm-up's cold build, captioned against the live registry
    page = "Reference/Manual.md"
    keep_file(warm, page, "---\ntitle: The renamed handbook\n---\n# The renamed handbook\n")
    if imported:
        # What the store-mode importer commits for an outside edit to a file that it does not own.
        write.commit(writer, write.StoreChange(
            write.Origin.OUTSIDE_EDITOR, "an outside change to a file that the store does not own", refresh=(page,),
        ))
        assert semantic_contract.build_corpus_context(warm).pages[page].title == "The renamed handbook"
    edit(warm, create(warm, "A later governed save"))
    later = semantic_contract.build_corpus_context(warm)
    assert later.pages[page].title == "The renamed handbook"
    assert later.as_dict() == full_build(warm, monkeypatch).as_dict()
    resolver = semantic_contract.current_store_writer_resolver(warm)
    assert resolver is not None
    assert maps(resolver) == maps(vault_module.WikilinkResolver(warm))


def catalogue_triple(root):
    with read.snapshot(root) as view:
        return read.vault_triple(view.connection, view.revision)


def test_the_resident_catalogue_resolver_is_bounded_and_a_stale_one_is_released(tmp_path):
    """Defect that this guards: a resolver over every catalogue row (megabytes per vault) that the process keeps
    for ever, for each vault that it ever committed to and after the triple it stands at has passed. The
    map keeps the vaults that a commit used last, and a lookup at another triple releases the entry."""
    triple, other = (1, 1, "store:1:1"), (1, 2, "store:2:1")
    roots = [tmp_path / name for name in ("first", "second", "third")]
    for root in roots:
        resident_catalogue.remember(root, triple, ({}, vault_module.WikilinkResolver.from_entries(root, [])))
    assert [resident_catalogue.held(root, triple) is not None for root in roots] == [False, True, True]
    assert resident_catalogue.held(roots[1], other) is None
    assert resident_catalogue.held(roots[1], triple) is None, "the stale entry stayed held"
    resident_catalogue.forget()
    assert resident_catalogue.held(roots[2], triple) is None


@pytest.mark.parametrize("release", [
    pytest.param(lambda root, scratch: mode.forget_read_mode(root), id="the-vault-leaves-store-mode"),
    pytest.param(lambda root, scratch: find.unload_ram_caches(pages=True), id="an-idle-process-hands-memory-back"),
])
def test_the_resident_catalogue_resolver_goes_when_its_owner_does(warm, tmp_path, release):  # noqa: F811
    """Defect that this guards: a vault that left store mode, or a process that went idle, that still holds the
    resolver that its last commit left."""
    edit(warm, create(warm, "Probe page"))
    triple = catalogue_triple(warm)
    assert resident_catalogue.held(warm, triple) is not None, "the commit left no resolver, so this proved nothing"
    release(warm, tmp_path)
    assert resident_catalogue.held(warm, triple) is None


def full_walk(root, monkeypatch):
    """The disk census with no store: every Markdown file that either production walk reads."""
    with monkeypatch.context() as scoped:
        scoped.setattr(semantic_contract, "_store_census_owns", lambda _root: None)
        return semantic_contract._disk_page_census(root)


def stored_paths(root):
    with read.snapshot(root) as view:
        return {meta.path for meta in view.pages()}


def test_the_disk_census_of_a_store_vault_is_the_full_walk_less_the_stored_pages(warm, monkeypatch):  # noqa: F811
    """Defect that this guards: a census that leaves out a file that the store does not own (a Records view, a
    reference page, a sync-conflict copy, a dot-named file, a file outside the Knowledge Base), so that an edit
    to it never reaches the corpus. It is the full walk of the disk less the files that the store holds."""
    keep_file(warm, f"{KB}/Notes/Note 2.sync-conflict-20260101-120000-ABCDEFG.md")
    keep_file(warm, f"{KB}/Notes/.hidden.md")
    keep_file(warm, "Loose.md")
    census = semantic_contract._disk_page_census(warm)
    walked = full_walk(warm, monkeypatch)
    held = stored_paths(warm)
    assert census is not None and walked is not None
    assert held & {entry[0] for entry in walked}, "the vault must hold stored pages whose files the census leaves out"
    assert census == frozenset(entry for entry in walked if entry[0] not in held)
    for rel in (f"{KB}/Records/Work/view.md", "Reference/Manual.md", "Loose.md"):
        assert rel in {entry[0] for entry in census}


class WithoutLinkCount:
    """A directory entry as Windows lists it: ``stat()`` reports no link count (the documented ``os.DirEntry.stat``)."""

    def __init__(self, entry):
        self._entry = entry

    def __getattr__(self, name):
        return getattr(self._entry, name)

    def stat(self, **kwargs):
        info = self._entry.stat(**kwargs)
        fields = {name: getattr(info, name) for name in dir(info) if name.startswith("st_")}
        return types.SimpleNamespace(**{**fields, "st_nlink": 0})


@pytest.mark.parametrize("withheld", [False, True], ids=["a-listing-that-reports-links", "a-listing-that-withholds-them"])
def test_a_patched_census_entry_equals_the_walks_for_the_same_file(warm, monkeypatch, withheld):  # noqa: F811
    """Defect that this guards: a census entry that the walk and the patch of a save record differently (a
    listing that withholds the link count, as Windows does, against the stat that the patch takes), so that every
    census read after a save sees a changed file and builds the corpus from nothing. The entry of the same file,
    with a second hard link, is the same from the walk and from the patch, and holds that link."""
    page = keep_file(warm, "Reference/Linked.md", "---\ntitle: Linked\n---\n")
    os.link(page, page.with_name("Linked copy.bin"))
    if withheld:
        listing = types.SimpleNamespace(**{name: getattr(os, name) for name in dir(os) if not name.startswith("__")})
        listing.scandir = lambda path: (WithoutLinkCount(entry) for entry in os.scandir(path))
        monkeypatch.setattr(semantic_contract, "os", listing)
    walked = {entry[0]: entry for entry in semantic_contract._disk_page_census(warm)}["Reference/Linked.md"]
    patched = semantic_contract._patch_markdown_census(
        warm, (), changed_paths=("Reference/Linked.md",), deleted_paths=()
    )
    assert patched == (walked,)
    assert walked[5] == 2, "the entry holds the link count that the vault walk's rule reads"


def test_a_patched_census_leaves_out_a_link_as_the_walk_does(warm):  # noqa: F811
    """Defect that this guards: a census that the patch of a save and the walk build differently for a page that
    became a symbolic link (the patch following it, as ``stat`` does, where the walk reads ``lstat`` and leaves the
    link out), so that the next census read sees a changed census and builds the corpus from nothing. After the
    swap, the patch of the pre-swap census is the census that the walk takes."""
    page = keep_file(warm, "Reference/Linked.md", "---\ntitle: Linked\n---\n")
    before = tuple(sorted(semantic_contract._disk_page_census(warm)))
    assert "Reference/Linked.md" in {entry[0] for entry in before}
    swap_for_a_link_to_a_copy(page)
    patched = semantic_contract._patch_markdown_census(
        warm, before, changed_paths=("Reference/Linked.md",), deleted_paths=()
    )
    walked = tuple(sorted(semantic_contract._disk_page_census(warm)))
    assert "Reference/Linked.md" not in {entry[0] for entry in walked}, "the census leaves out the link, as the vault walk does"
    assert patched == walked


def test_an_alias_below_the_knowledge_base_still_refuses_the_census(warm):  # noqa: F811
    """Defect that this guards: an alias that the corpus walk refuses (it can hide or duplicate pages) that the
    census vouches for, so that a cached corpus outlives it. The census stays as strict as the walk it mirrors,
    in a folder that the store owns too."""
    alias = warm / KB / "Notes" / "Linked"
    alias.symlink_to(warm / "Reference", target_is_directory=True)
    assert semantic_contract._disk_page_census(warm) is None
    alias.unlink()
    assert semantic_contract._disk_page_census(warm) is not None


def test_a_store_vault_lends_its_link_snapshot_after_a_cold_start_and_after_each_commit(served, writer, corpus_cache_on):  # noqa: F811
    """Defect that this guards: a store-mode vault keeps no freshness registry live and drops the corpus event
    caption at each commit, so the link borrow, which asked for the file-mode proof, always declined. Every
    `cited_by` read then answered `unavailable`, though the vault's pages and the citing row were resident.
    The borrow is lent after a cold build and after a commit, at the commit's generation, and the citation
    of a page by a record reads `ready`."""
    target = f"{KB}/Notes/Target.md"
    write.commit(writer, read_write.put(
        target, f"---\nexomem_id: {TARGET_ID}\ntitle: Target\n---\n# Target\n".encode()))
    writer.create_collection(collection_path("Log"), log_text(), why="declare", scaffold=False)
    with request_scope(owner_principal()):
        append(writer, {"page": f"exomem://memory/{TARGET_ID}"})
    _ready(writer)
    semantic_contract.build_corpus_context(served)  # a cold start: nothing has captioned the corpus against a registry
    lent, declined = semantic_contract.borrow_link_snapshot(served)
    assert declined is None and lent is not None
    assert target in lent.reference_owners[TARGET_ID]

    later = create(served, "After the cold start")
    lent, declined = semantic_contract.borrow_link_snapshot(served)
    assert declined is None and lent is not None, "a commit retired the proof that the borrow asks for"
    assert later.removesuffix(".md") in lent.resolver.full_paths, "the lent snapshot is the generation before the commit"

    with request_scope(owner_principal()):
        reply = page_citations.inbound_citations(f"exomem://memory/{TARGET_ID}", served)
    assert (reply["state"], reply["count"]) == ("ready", 1)


@pytest.mark.parametrize("outside", ["created", "deleted"])
def test_the_link_snapshot_follows_an_outside_change_to_a_file_the_store_does_not_own(served, writer, corpus_cache_on, outside):  # noqa: F811
    """Defect that this guards: the borrow lends the files that the store does not own as of the last build.
    That holds only while the commit that the watcher's importer makes for an outside change moves the corpus,
    so a new file is lent and a deleted one is dropped with no build between: a link to a new reference page
    would read as missing, and a deleted twin would make a bare title ambiguous, until some reader built."""
    page = "Reference/Lonely Lantern.md"
    if outside == "deleted":
        keep_file(served, page, "---\ntitle: Lonely Lantern\n---\n# Lonely Lantern\n")
    semantic_contract.build_corpus_context(served)
    stem = page.removesuffix(".md")
    lent, _ = semantic_contract.borrow_link_snapshot(served)
    assert (stem in lent.resolver.full_paths) is (outside == "deleted")

    if outside == "created":
        keep_file(served, page, "---\ntitle: Lonely Lantern\n---\n# Lonely Lantern\n")
    else:
        (served / page).unlink()
    # What the importer commits for an outside change to a file that the store does not own.
    write.commit(writer, write.StoreChange(
        write.Origin.OUTSIDE_EDITOR, "an outside change to a file that the store does not own", refresh=(page,),
    ))
    lent, declined = semantic_contract.borrow_link_snapshot(served)
    assert declined is None and lent is not None
    assert (stem in lent.resolver.full_paths) is (outside == "created")
