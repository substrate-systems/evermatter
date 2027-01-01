"""Release verdicts that a store-mode write's corpus admission keeps from one save to the next.

Each store-mode save admits its whole corpus before it commits. A kept verdict must be the verdict that a
fresh decision gives, for every caller, after every change that can move one; and a save that changes one
page must decide that page again, not every page of the vault.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import sqlite3
import time
from contextlib import closing, contextmanager, suppress

import pytest
import test_vault_store_write_cost as write_cost
from test_collection_store_writer import CID, OTHER
from test_connector_boundary import PRIVATE, PUBLIC, RESIDUAL, configured_boundary  # noqa: F401
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import HEALTH, note, record_file, settle_lineage
from test_vault_store_admission_batches import apply_case, exception_corpus
from test_vault_store_migration import DIAGRAM, build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import put, stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_served import store_thread
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    call_spans,
    context_refs,
    memory_refs,
    move_file,
    relation_registry,
    semantic_contract,
    writer_lease,
)
from evermatter import structured_collections as collections
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    connection,
    export,
    history,
    preview,
    replica,
    runtime,
    schema,
)
from evermatter.collection_store import governance as store_governance
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import egress, lifecycle, policy
from evermatter.governance.principal import (
    RequestPrincipal,
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import (
    importer,
    projector,
    rederive,
    scope_pass,
    sensitivity_lineage,
    write,
)

OPEN = "Knowledge Base/Notes/Open.md"
VIDEO = "Knowledge Base/Evidence/Video/clip.mp4.md"
FRAME = "Knowledge Base/Evidence/Video/clip.mp4.frames/scene-001.jpg.md"
RAW = "Knowledge Base/Notes/__exomem_raw_v1__original.md"
RAW_SOURCE = "Knowledge Base/Sources/__exomem_raw_v1__ledger.md"
RAW_PART = "Knowledge Base/Sources/__exomem_raw_v1__ledger.parts/part-01.md"
#: Pages whose verdict reads only the caller, the policy, their own bytes and their parent's bytes.
KEPT = (OPEN, VIDEO, FRAME, RAW, RAW_SOURCE, RAW_PART)


@contextmanager
def bound(root):
    """The store thread's writer, bound as a store-mode write binds it."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        held = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), held, False))
        try:
            yield held
        finally:
            preview._BOUND.reset(token)


def decided_paths(monkeypatch):
    """The paths that each kept admission had to decide, one set per admission."""
    from evermatter.governance import admission_memo

    calls = []
    decide = admission_memo.decide

    def recording(root, key, paths, decide_many, who):
        asked = set()
        calls.append(asked)
        return decide(root, key, paths, lambda wanted: asked.update(wanted) or decide_many(wanted), who)

    monkeypatch.setattr(admission_memo, "decide", recording)
    return calls


def admit(root, who, paths, *, kept):
    with request_scope(who):
        return egress.admitted(egress.restricted_release_filter(root), paths, kept=kept)


def page(frontmatter):
    return f"---\n{frontmatter}---\n\nA beacon links to [[Beacon]].\n".encode()


@pytest.mark.timeout(300)
def test_a_kept_verdict_is_the_fresh_verdict_after_each_change(vault, monkeypatch):  # noqa: F811
    """Defect: a verdict kept from an earlier save outlives a change that moves it, so a restricted caller's
    corpus admits a page that a fresh decision withholds, or loses one that it releases.

    The memo is warm before each change. After it, each caller's kept admission is the fresh one, and a
    change that moves a verdict moved one, or this test proves nothing.
    """
    corpus = exception_corpus(vault)
    for rel, frontmatter in ((RAW_SOURCE, "title: Ledger\ntype: source\ntags: [secret]\n"),
                             (RAW_PART, "title: Ledger part\npart_of: ../__exomem_raw_v1__ledger.md\n")):
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_bytes(page(frontmatter))
    apply_case(corpus, corpus.selectors[0], False)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    paths = [path for path in [*corpus.paths, RAW_SOURCE, RAW_PART] if ".." not in path]
    callers = {
        "owner": owner_principal(surface="mcp"),
        # A connector client's login names its issuer, which RAW authority reads.
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", issuer_family="mcp-local"),
        "restricted audit": RequestPrincipal(
            audience_id=EXTERNAL.audience_id, surface="mcp", issuer_family="mcp-local", purpose="audit"),
    }
    calls = decided_paths(monkeypatch)
    tombstones = set()
    real_tombstones = lifecycle.tombstoned_paths
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: real_tombstones(root) | frozenset(tombstones))

    with bound(vault) as held:
        def commit(change):
            write.commit(held, change)

        def hold_open():
            with closing(connection.open_reader(connection.store_path(vault))) as reader:
                revision, sha256 = reader.execute(
                    "SELECT revision, sha256 FROM store_pages WHERE path = ?", (OPEN,)).fetchone()
            with held.handle.transaction() as tx:
                tx.execute(
                    "INSERT INTO store_held(path, kind, base_revision, store_revision, sha256, body, detected_at) "
                    "VALUES (?, 'edit', ?, ?, ?, ?, '2026-01-01T00:00:00Z')", (OPEN, revision, revision, sha256, b"held edit"))

        events = (
            # (event, action, whether it moves a verdict, pages it must decide again, pages it must not)
            ("no change", lambda: None, False, (), KEPT),
            ("retag an ordinary page", lambda: commit(put(OPEN, page("title: Open\ntags: [secret]\n"))),
             True, (OPEN,), (FRAME, RAW_PART)),
            ("untag the frame's video", lambda: commit(put(VIDEO, page("title: Video\ntype: source\n"))),
             True, (VIDEO, FRAME), (OPEN, RAW_PART)),
            ("retag the frame's video", lambda: commit(put(VIDEO, page("title: Video\ntype: source\ntags: [secret]\n"))),
             True, (VIDEO, FRAME), (OPEN, RAW_PART)),
            ("edit the RAW part's source", lambda: commit(put(RAW_SOURCE, page("title: Ledger 2\ntype: source\ntags: [secret]\n"))),
             False, (RAW_SOURCE, RAW_PART), (OPEN, FRAME)),
            ("edit a RAW page", lambda: commit(put(RAW, page("title: RAW 2\n"))), False, (RAW,), (OPEN, FRAME)),
            ("delete the frame's video", lambda: commit(write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(VIDEO),))),
             True, (FRAME,), (OPEN, RAW_PART)),
            ("restore the frame's video", lambda: commit(put(VIDEO, page("title: Video\ntype: source\ntags: [secret]\n"))),
             True, (VIDEO, FRAME), (OPEN, RAW_PART)),
            ("narrow the selector", lambda: apply_case(corpus, 'paths: ["Notes/Open.md"]', False), True, (), ()),
            ("restore the selector", lambda: apply_case(corpus, corpus.selectors[0], False), True, (), ()),
            ("grant the restricted audience", lambda: apply_case(corpus, corpus.selectors[0], True), True, (), ()),
            ("revoke the grant", lambda: apply_case(corpus, corpus.selectors[0], False), True, (), ()),
            ("tombstone kept pages", lambda: tombstones.update({OPEN, FRAME, RAW_PART}), True, (), ()),
            ("lift the tombstones", tombstones.clear, True, (), ()),
            ("hold a stored page", hold_open, False, (), KEPT),
            # An excluded page is withheld from a restricted caller, whose verdicts the access file
            # then keys.
            ("exclude a folder from the index", lambda: (vault / "Knowledge Base/_access.yaml").write_text(
                "excluded:\n  - Notes\n"), True, (OPEN, RAW), ()),
            ("exclude another folder", lambda: (vault / "Knowledge Base/_access.yaml").write_text(
                "excluded:\n  - Evidence\n"), True, (OPEN, VIDEO), ()),
            ("exclude nothing", (vault / "Knowledge Base/_access.yaml").unlink, True, (), ()),
        )
        fresh = {name: admit(vault, who, paths, kept=False) for name, who in callers.items()}
        for name, who in callers.items():
            assert admit(vault, who, paths, kept=True) == fresh[name], ("warm-up", name)
        assert fresh["owner"] != fresh["restricted"], "each caller is withheld something different"
        for event, action, moves, again, kept in events:
            action()
            before, calls[:] = fresh, []
            kept_now = {name: admit(vault, who, paths, kept=True) for name, who in callers.items()}
            asked = set().union(*calls)
            fresh = {name: admit(vault, who, paths, kept=False) for name, who in callers.items()}
            assert kept_now == fresh, event
            assert (fresh != before) == moves, (event, "the event must move a verdict, or a stale memo would pass")
            assert set(again) <= asked, (event, "a page that the change touched is decided again", asked)
            assert not asked & set(kept), (event, "an unchanged page keeps its verdict", asked)


@pytest.mark.timeout(300)
def test_a_page_whose_parent_media_names_no_file_is_stored_and_decided_each_save(vault, monkeypatch):  # noqa: F811
    """Defect: a page whose ``parent_media`` has no file name, such as "/", made the migration and every store
    commit raise ValueError, because its facts asked for the frames folder of a path with no name. The page
    migrates and commits, and its admission is decided on every save, never kept: it claims a parent it lacks."""
    corpus = exception_corpus(vault)
    odd = "Knowledge Base/Notes/Odd frame.md"
    (vault / odd).write_bytes(page('title: Odd frame\nparent_media: "/"\n'))
    apply_case(corpus, corpus.selectors[0], False)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    calls = decided_paths(monkeypatch)
    restricted = RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", issuer_family="mcp-local")
    with bound(vault) as held:
        write.commit(held, put(odd, page('title: Odd frame, edited\nparent_media: "/"\n')))
        for who in (owner_principal(surface="mcp"), restricted, restricted):
            calls[:] = []
            assert admit(vault, who, [odd], kept=True) == admit(vault, who, [odd], kept=False)
            assert odd in set().union(*calls), "a page that claims a parent it lacks is decided again"


@pytest.mark.timeout(300)
def test_a_withhold_from_an_unreadable_input_lasts_one_save(vault, monkeypatch):  # noqa: F811
    """Defect: a decision that cannot read one of its inputs withholds the page, and a kept withhold would hide
    the page from that caller's corpus until the page changed. The next save decides it again and admits it."""
    corpus = exception_corpus(vault)
    apply_case(corpus, corpus.selectors[0], False)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    who = owner_principal(surface="mcp")
    decide = egress._decide_path
    failing = {FRAME}

    def flaky(root, rel_path, **options):
        # A stat or read that fails once, as a page being replaced on disk does.
        if rel_path in failing:
            failing.discard(rel_path)
            return None
        return decide(root, rel_path, **options)

    with bound(vault):
        monkeypatch.setattr(egress, "_decide_path", flaky)
        assert FRAME not in admit(vault, who, [FRAME, VIDEO], kept=True)
        assert FRAME in admit(vault, who, [FRAME, VIDEO], kept=True)


def grow_dependents(held, start, count, *, on_disk):
    """Commit ``count`` scene frames, each with its video, and ``count`` RAW notes: pages whose release reads
    another page or the caller's RAW authority, which the scope class route never decides."""
    puts = []
    for number in range(start, start + count):
        video = f"Knowledge Base/Evidence/Video/clip-{number}.mp4"
        bodies = {
            f"{video}.md": f"---\ntitle: Clip {number}\ntype: source\n---\nA clip of the tide.\n",
            f"{video}.frames/scene-001.jpg.md": (
                f"---\ntitle: Frame {number}\ntype: source\nparent_media: {video}\n---\nA frame of the tide.\n"
            ),
            f"Knowledge Base/Notes/__exomem_raw_v1__tide-{number}.md": (
                f"---\ntitle: Tide reading {number}\n---\nA raw tide reading.\n"
            ),
        }
        for rel, body in bodies.items():
            puts.append(write.PagePut(rel, body.encode()))
            (on_disk / rel).parent.mkdir(parents=True, exist_ok=True)
            (on_disk / rel).write_bytes(body.encode())
    write.commit(held, write.StoreChange(write.Origin.GOVERNED, "growth", puts=tuple(puts)))


@pytest.mark.timeout(300)
def test_a_save_after_a_save_decides_the_pages_it_changed_not_the_vault(served, writer, monkeypatch):  # noqa: F811
    """Defect: each store-mode save decided every scene frame and RAW page of the vault again, one at a time,
    for its corpus admission: 44% of a save at 17,000 pages. A create and an edit by the owner are measured
    at N and 2N such pages, each also a file: the pages decided are the ones the save changes, plus a
    constant, whatever the page count."""
    write_cost.grow(writer, 1, 8, on_disk=served)
    grow_dependents(writer, 1, 12, on_disk=served)
    restrict_external(served, "tags: [secret]")
    runtime._SERVING.pop(served, None)
    write_cost.edit(served, write_cost.create(served, "Warm-up"))
    decided = []
    decide = egress._decide_path
    monkeypatch.setattr(egress, "_decide_path", lambda *args, **kwargs: decided.append(args) or decide(*args, **kwargs))
    measured = []
    for title, more in (("First probe", 0), ("Second probe", 12)):
        if more:
            grow_dependents(writer, 1000, more, on_disk=served)
            # The pages just committed are new to every save's admission; the next save decides them once.
            write_cost.edit(served, write_cost.create(served, "Catch-up"))
        pages = write_cost.page_count(served)
        decided.clear()
        path = write_cost.create(served, title)
        created = len(decided)
        decided.clear()
        write_cost.edit(served, path)
        measured.append((pages, created, len(decided)))
    report = json.dumps(measured)
    (pages_n, create_n, edit_n), (pages_2n, create_2n, edit_2n) = measured
    assert pages_2n - pages_n >= 3 * 12, report
    assert create_2n - create_n <= 2, report
    assert edit_2n - edit_n <= 2, report


def grow_rows(store_writer, start, count):
    """Append ``count`` rows to the Work collection and write each row's view."""
    for number in range(start, start + count):
        store_writer.append_record(CID, item={"title": f"Row {number}"}, item_key=row_key(number), why="growth")
    store_writer.reconcile_views(limit=1024)


def row_key(number):
    return f"{number:08d}-1111-4111-8111-111111111111"


def collection_views(root):
    """Every page that a collection of the store writes, as its files on disk hold it."""
    with closing(connection.open_reader(connection.store_path(root))) as reader:
        paths = [path for (path,) in reader.execute("SELECT path FROM projection_state ORDER BY path")]
    return [path for path in paths if (root / path).is_file()]


def projection_decisions(monkeypatch):
    """The paths whose release the store decided afresh, rather than reading a kept decision."""
    made = []
    subjects = store_governance.OperationAuthorization.projection_subjects

    def deciding(operation, path, **options):
        made.append(path)
        return subjects(operation, path, **options)

    monkeypatch.setattr(store_governance.OperationAuthorization, "projection_subjects", deciding)
    return made


def complete_an_export(coordinator):
    """What a completed export leaves outside the store: a retired fence and the export's evidence."""
    retired = writer_lease.CollectionStoreFenceState(writer_lease.COLLECTION_STORE_CAPABILITY, False, None, 1)
    coordinator.setattr(writer_lease.LeaseCoordinatorClient, "collection_store_fence", lambda client: retired)
    coordinator.setattr(export, "completed_retirement_binding",
                        lambda root, client, sid, *, fence: ("2026-11-24T00-00-00Z", ("export evidence",)))


@pytest.mark.timeout(300)
def test_a_save_after_a_save_decides_no_collection_view_again(served, writer, monkeypatch):  # noqa: F811
    """Defect: each store-mode save proved every collection view of the vault again for its corpus admission,
    twice, because a vault commit cleared the store's release cache: 65% of a create with 334 views. A
    create and an edit by the owner are measured at N and 2N views, each a file: the views decided afresh
    are the ones that the save changes, plus a constant, whatever the view count."""
    write_cost.grow(writer, 1, 8, on_disk=served)
    runtime._SERVING.pop(served, None)
    made = projection_decisions(monkeypatch)
    measured = []
    for title, start in (("First probe", 100), ("Second probe", 200)):
        grow_rows(writer, start, 16)
        # The views just written are new to every save's admission; the next save decides them once.
        write_cost.edit(served, write_cost.create(served, f"Catch-up {start}"))
        views = len(collection_views(served))
        made.clear()
        path = write_cost.create(served, title)
        created = len(made)
        made.clear()
        write_cost.edit(served, path)
        measured.append((views, created, len(made)))
    report = json.dumps(measured)
    (views_n, create_n, edit_n), (views_2n, create_2n, edit_2n) = measured
    assert views_2n - views_n >= 16, report
    assert create_2n - create_n <= 2, report
    assert edit_2n - edit_n <= 2, report


@pytest.mark.timeout(300)
def test_an_owners_corpus_admission_decides_no_collection_view_when_the_store_kept_no_decision(
    served, writer, monkeypatch  # noqa: F811
):
    """Defect: a bound store hands the owner a release filter too, so the corpus that an owner's store-thread
    save builds decided every collection view of the vault again whenever a commit had dropped the kept
    decisions, which took minutes on a large vault while the saves queued behind it were refused as busy.
    The owner is withheld nothing from its corpus, so building it decides no view, however the kept
    decisions stand. (The views that a save itself changes are decided elsewhere, a constant few.)"""
    write_cost.grow(writer, 1, 8, on_disk=served)
    runtime._SERVING.pop(served, None)
    grow_rows(writer, 100, 16)
    views = len(collection_views(served))
    writer.handle.release_cache.clear()  # nothing kept: each view that the build decides is decided afresh
    made = projection_decisions(monkeypatch)

    with request_scope(owner_principal(surface="mcp")):
        semantic_contract.build_corpus_context_with_census(served)

    assert views >= 16
    assert not made, f"the owner's corpus build decided {len(made)} of {views} views"


def settle_views(store):
    """Run the views tick as the serving store thread does: one path per transaction until none is pending."""
    after = ""
    while after is not None:
        after = store.reconcile_views(limit=1, after=after, pending_only=True)["next_path"]


@pytest.mark.timeout(300)
def test_a_record_write_to_one_collection_decides_no_view_of_another_again(served, writer, monkeypatch):  # noqa: F811
    """Defect: a record write to one collection dropped every kept view decision of the store, and so did the
    views tick that installs the written row's view, so the next save decided the views of collections that
    nothing touched, and each history page of them again.

    Each caller's admission is warm. A row goes to the Planning collection, and the views tick installs its
    view, one path per transaction as the serving store thread does. The next admission decides Planning's
    views and no view of another collection, and each caller's admission is the one that an empty release
    cache gives, the withheld views among them.
    """
    grow_rows(writer, 100, 2)
    settle_views(writer)
    restrict_external(served, "tags: [secret]")
    callers = {
        "owner": owner_principal(surface="mcp"),
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp"),
        "restricted audit": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", purpose="audit"),
    }
    paths = collection_views(served)
    for who in callers.values():
        admit(served, who, paths, kept=True)
    made = projection_decisions(monkeypatch)
    writer.append_record(OTHER, item={"title": "Plan one"}, item_key=row_key(1), why="growth")
    settle_views(writer)
    paths = collection_views(served)
    planning = {path for path in paths if path.startswith("Knowledge Base/Planning/")}
    assert len(planning) > 1 and len(paths) - len(planning) > 8, "Planning gained a view; others hold theirs"
    kept = {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
    assert made and set(made) <= planning, sorted(set(made) - planning)
    writer.handle.release_cache.clear()
    assert kept == {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
    assert kept["restricted"] < kept["owner"], "the restricted caller is still withheld views of other collections"


def queue_page_pass(store_writer):
    # An older build derived the pages with a different admission version.
    with store_writer.handle.transaction() as tx:
        tx.execute("DELETE FROM store_meta WHERE key = ?", (rederive.ADMISSION_VERSION,))


@pytest.mark.timeout(300)
@pytest.mark.parametrize("tag_rule", [False, True], ids=["no-rules", "tag-rule"])
def test_the_vault_stores_own_bookkeeping_on_the_store_thread_decides_no_view_again(
        served, writer, monkeypatch, tag_rule):  # noqa: F811
    """Defect: the store thread's own bookkeeping of the vault store (the importer's sweep record, the projector's
    record of a held edit, a move or a removal, the writer's drop of a binary move's record, the scope pass, the replica publisher's record of a step) wrote the
    writer connection with no accounting.
    The release cache read each as an unrecorded write and dropped every kept view decision, so the next save
    decided every collection view again while other work waited for the store.

    Each caller's admission is warm. Each job runs through its production path. The next admission decides no
    view again and the cache drops nothing; each caller's admission is the one that an empty release cache
    gives. The views tick, which does change one collection's views, decides that collection's views again
    and says which it wrote; so does a batch of the derived index backfill, which writes one collection's
    index rows. A write that changes a collection's rows, made inside a collection-free transaction, still drops the kept decisions of every collection.
    """
    grow_rows(writer, 100, 3)
    settle_views(writer)
    if tag_rule:
        restrict_external(served, "tags: [secret]")
    held, moved = "Knowledge Base/Notes/Held.md", "Knowledge Base/Notes/Moved.md"
    archived = "Knowledge Base/Notes/Archive/Moved.md"
    for path in (held, moved):
        write.commit(writer, put(path, page("title: Note\n")))
    projecting = projector.Projector(served, run=lambda work: work(writer))
    importing = importer.Importer(served, run=lambda work: work(writer))
    projecting.run_pass()
    callers = {
        "owner": owner_principal(surface="mcp"),
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp"),
    }
    paths = collection_views(served)
    cache = writer.handle.release_cache
    made = projection_decisions(monkeypatch)
    retry = scope_pass.Retry()

    def scope_pass_to_the_end():
        while scope_pass.settle(served, writer, retry) == rederive.ADVANCED:
            pass

    def hold_a_persons_edit():
        (served / held).write_bytes(page("title: Note\nby: hand\n"))
        write.commit(writer, put(held, page("title: Note\nby: store\n")))
        assert projecting.run_pass().held == 1

    def move_a_page():
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", moves=(write.PageMove(moved, archived),)))
        projecting.run_pass()
        assert (served / archived).is_file() and not (served / moved).exists()

    def remove_a_page():
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "test", deletes=(write.PageDelete(archived),)))
        projecting.run_pass()
        assert not (served / archived).exists()

    def move_a_binary():
        # The writer's own rename and its record's drop, after a binary's move commits.
        move_file.move_file(served, old_path=DIAGRAM, new_path="Knowledge Base/Notes/Archive/diagram.bin")
        assert (served / "Knowledge Base/Notes/Archive/diagram.bin").is_file()

    def record_replica_bookkeeping():
        # The replica publisher's own record of a publication step, which writes only `store_meta`.
        publisher = replica._Publisher(served, writer.handle, lambda: True, time.monotonic() + 600, None)
        publisher.bookkeeping({schema.META_ADOPTED_FOREIGN_REPLICA: "0" * 64})
        publisher.bookkeeping({schema.META_ADOPTED_FOREIGN_REPLICA: None})

    def write_a_row_in_a_free_transaction():
        with writer.handle.transaction(collection_free=True):
            writer._execute("UPDATE item_rows SET body = body WHERE item_key = ?", (row_key(101),))

    background = {
        "the importer's sweep": importing.sweep,
        "the projector holds a person's edit": hold_a_persons_edit,
        "the projector moves a file": move_a_page,
        "the projector removes a file": remove_a_page,
        "the scope pass": scope_pass_to_the_end,
        "the page pass": lambda: rederive.settle(served, writer, pages=1),
        "the writer moves a binary": move_a_binary,
        "the replica publisher's bookkeeping": record_replica_bookkeeping,
    }

    def publish_views_of_one_collection():
        # The views tick: it records what it wrote, naming each collection whose views it changed.
        writer.invalidate_history_pages()
        settle_views(writer)

    def backfill_derived_rows_of_one_collection():
        writer.backfill_derived(CID, limit=1)

    # The first batch of a build creates its tables, a schema change that drops every decision; later batches write rows.
    writer.backfill_derived(CID, limit=1)
    wrong = []
    scoped = ("the views tick", "the derived index backfill")
    named = {
        "the views tick": publish_views_of_one_collection,
        "the derived index backfill": backfill_derived_rows_of_one_collection,
        "a collection write in a collection-free transaction": write_a_row_in_a_free_transaction,
    }
    for event, action in {**background, **named}.items():
        if event == "the page pass":
            queue_page_pass(writer)
        for _ in range(2):
            for who in callers.values():
                admit(served, who, paths, kept=True)
        cache.last_drop = None
        made.clear()
        result = action()
        if event == "the page pass":
            assert result == rederive.ADVANCED
        kept = {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
        decided_again, dropped = list(made), cache.last_drop
        writer.handle.release_cache.clear()
        assert kept == {name: admit(served, who, paths, kept=True) for name, who in callers.items()}, event
        if event in background and (decided_again or dropped):
            wrong.append((event, "decided again", len(decided_again), "dropped by", dropped))
        elif event == "the views tick" and not (0 < len(decided_again) < len(paths) and dropped.startswith("view write ")):
            wrong.append((event, "decided again", len(decided_again), "of", len(paths), "dropped by", dropped))
        elif event == "the derived index backfill" and not (len(decided_again) < len(paths) and str(dropped).startswith("view write ")):
            wrong.append((event, "decided again", len(decided_again), "of", len(paths), "dropped by", dropped))
        elif event not in background and event not in scoped and not set(decided_again) >= set(paths):
            wrong.append((event, "decided again", len(decided_again), "of", len(paths)))
    assert not wrong, "\n".join(map(str, wrong))


@pytest.mark.timeout(300)
def test_a_kept_view_decision_is_the_fresh_decision_after_each_change(served, writer, monkeypatch):  # noqa: F811
    """Defect: a view's release decision, kept from one save to the next, outlives a change that moves it, so
    a caller's corpus admits a view that a fresh decision withholds, or loses one that it releases.

    The kept decisions are warm before each change. After it, each caller's admission of every view is the
    one that an empty release cache gives. A change that moves a verdict moved one, or this test proves
    nothing. A save that changes no collection decides no view again, and one that changes an input a
    decision reads outside the store decides the views again.
    """
    grow_rows(writer, 100, 3)
    settle_views(writer)
    restrict_external(served, "tags: [secret]")
    scope = served / "Knowledge Base/_Governance/scopes/secret.yaml"
    policy_text = scope.read_text()
    paths = collection_views(served)
    edited = "Knowledge Base/Records/Work/Items/" + row_key(100) + ".md"
    view_bytes = (served / edited).read_bytes()
    changed = row_key(101)
    row_body = writer.connection.execute("SELECT body FROM item_rows WHERE item_key = ?", (changed,)).fetchone()[0]
    callers = {
        "owner": owner_principal(surface="mcp"),
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp"),
        "restricted audit": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp", purpose="audit"),
    }
    tombstones = set()
    real_tombstones = lifecycle.tombstoned_paths
    monkeypatch.setattr(lifecycle, "tombstoned_paths", lambda root: real_tombstones(root) | frozenset(tombstones))
    made = projection_decisions(monkeypatch)
    # What an event may decide again: only the other collection's views after a write that names it, and every
    # view after a write that names no collection.
    planning = {path for path in paths if path.startswith("Knowledge Base/Planning/")}
    only = {"append a row to the other collection while a view is edited by hand": planning,
            "append a row to the other collection": planning}
    every = {"write a row without naming its collection"}

    def fresh(who):
        writer.handle.release_cache.clear()
        return admit(served, who, paths, kept=True)

    def set_row_body(body):
        # A store write outside the writer's own statements, as a repair or a migration makes one.
        writer.connection.execute("UPDATE item_rows SET body = ? WHERE item_key = ?", (body, changed))

    def append_to_the_other_collection(number):
        # The views tick installs the written row's views, one path per transaction, after each write.
        writer.append_record(OTHER, item={"title": f"Plan {number}"}, item_key=row_key(number), why="growth")
        settle_views(writer)

    def invalidate_the_history_pages():
        writer.invalidate_history_pages()
        settle_views(writer)

    def write_without_naming_a_collection():
        # A writer statement that the cache accounts for but that names no collection (`reconcile_views` makes
        # one): `finish` cannot tell what it changed, so it keeps no decision of any collection.
        with writer.handle.transaction():
            writer._execute("UPDATE item_rows SET body = body WHERE item_key = ?", (changed,))

    def register_a_planning_value():
        # A manifest parse reads the vault's Planning values; the overlay is a vault page, so a vault commit.
        overlay = "schema_version: 1\nentries:\n  horizon.release-cycle: {}\n"
        write.commit(writer, put("Knowledge Base/_Schema/planning-values.yaml", overlay.encode()))

    with pytest.MonkeyPatch.context() as coordinator:
        events = (
            # (event, action, whether it moves a verdict, whether the kept admission decides views again:
            #  False for none, True for some, None for either)
            ("no change", lambda: None, False, False),
            ("save a note", lambda: write.commit(writer, put("Knowledge Base/Notes/Tide.md", page("title: Tide\n"))),
             False, False),
            ("edit a view", lambda: (served / edited).write_bytes(view_bytes + b"\nAn edit by hand.\n"), True, None),
            # The Work view stays edited, so each caller's kept withhold of it must survive a write elsewhere.
            ("append a row to the other collection while a view is edited by hand",
             lambda: append_to_the_other_collection(1), False, True),
            ("restore the view", lambda: (served / edited).write_bytes(view_bytes), True, None),
            ("append a row to the other collection", lambda: append_to_the_other_collection(2), False, True),
            ("write a row without naming its collection", write_without_naming_a_collection, False, True),
            # Every history view reads its own page state, which this marks pending and the tick publishes.
            ("invalidate the history pages", invalidate_the_history_pages, False, None),
            ("change a row outside the writer", lambda: set_row_body("Changed in the store."), True, None),
            ("restore the row", lambda: set_row_body(row_body), True, None),
            ("withhold the collection from the restricted audience",
             lambda: scope.write_text(policy_text.replace("tags: [secret]", 'paths: ["Records/Work/**"]')), True, None),
            ("restore the policy", lambda: scope.write_text(policy_text), True, None),
            # `tombstoned_paths` returns each tombstone in the stored spelling, so the stand-in does too.
            ("tombstone a row", lambda: tombstones.add(context_refs.stored(collections.record_ref(CID, changed))),
             True, None),
            ("lift the tombstone", tombstones.clear, True, None),
            # No verdict reads the Planning values today: a manifest parse validates saved views with them.
            ("register a vault Planning value", register_a_planning_value, False, True),
            ("complete an export of the collection store", lambda: complete_an_export(coordinator), True, True),
            ("enroll the store again", coordinator.undo, True, True),
        )
        before = {name: fresh(who) for name, who in callers.items()}
        assert before["owner"] != before["restricted"], "each caller is withheld something different"
        for name, who in callers.items():
            assert admit(served, who, paths, kept=True) == before[name], ("warm-up", name)
        for event, action, moves, again in events:
            action()
            made.clear()
            kept = {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
            decided_again = list(made)
            now = {name: fresh(who) for name, who in callers.items()}
            assert kept == now, event
            assert (now != before) == moves, (event, "the event must move a verdict, or a stale decision would pass")
            assert again is None or bool(decided_again) == again, (event, "decided again", decided_again)
            assert event not in only or set(decided_again) <= only[event], (event, "decided again", decided_again)
            assert event not in every or set(decided_again) >= set(paths), (event, "decided again", decided_again)
            before = now
            for who in callers.values():
                admit(served, who, paths, kept=True)


@pytest.mark.timeout(300)
def test_a_view_decision_is_not_kept_past_another_connections_commit(served, writer, monkeypatch):  # noqa: F811
    """Defect: a view's decision is kept, or served, after another connection committed to the store, which
    this connection's change count does not show. The decision may have read rows from both sides of the
    commit, and a kept one outlives the rows it read.

    One owner operation decides a view outside any read transaction, as an operation that shares the
    writer's release cache may. The next operation must decide that view again in both cases: a commit
    that lands while the decision runs and that a later read in it notices, and one that lands after it.
    """
    view = "Knowledge Base/Records/Work/Items/Original.md"
    content = (served / view).read_bytes()
    made = projection_decisions(monkeypatch)
    cache = writer.handle.release_cache
    commit_during = []
    subjects = store_governance.OperationAuthorization.projection_subjects

    def another_connection_commits():
        # A commit that leaves every row as it was. SQLite skips a write of equal values, so this one moves a
        # value and moves it back.
        with closing(sqlite3.connect(connection.store_path(served), timeout=30)) as other, other:
            other.execute("UPDATE store_mode SET revision = revision + 1 WHERE id = 1")
            other.execute("UPDATE store_mode SET revision = revision - 1 WHERE id = 1")

    def subjects_then_commit(operation, path, **options):
        targets = subjects(operation, path, **options)
        if commit_during:
            another_connection_commits()
            operation.cache.check()  # A later read in the same decision, such as a history page's, notices it.
        return targets

    monkeypatch.setattr(store_governance.OperationAuthorization, "projection_subjects", subjects_then_commit)

    def decide():
        with request_scope(owner_principal(surface="mcp")):
            operation = store_governance.OperationAuthorization(served, writer.connection, mutation=False,
                                                                cache=cache)
            made.clear()
            decision = operation.projection_decision(view, content=content, manifest_for=operation.field_manifest)
            return decision.level, len(made)

    assert decide() == (6, 1)
    assert decide() == (6, 0), "an unchanged view keeps its decision"
    cache.clear()
    commit_during.append(True)
    assert decide() == (6, 1)
    commit_during.clear()
    assert decide() == (6, 1), "a decision that a commit landed under is decided again"
    assert decide() == (6, 0)
    another_connection_commits()
    assert decide() == (6, 1), "a commit after a kept decision drops it"


def _edit_in_another_process(environment, root, key, title, container_hash, item_version):
    """One recorded commit on the Work collection, by a writer in a fresh interpreter."""
    os.environ.clear()
    os.environ.update(environment)
    with library_scope(), connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        CollectionWriter(root, handle).update_record(CID, item_key=key, changes={"title": title}, why="edit",
                                                     expected_container_hash=container_hash,
                                                     expected_item_version=item_version)


@contextmanager
def beside(root, store_writer):
    """A read beside the store thread, as `StoreServer.read_beside` makes one: a reader of its own, one read
    transaction, and a snapshot handle bound for the call, whose release cache ends with it."""
    handle = store_writer.handle
    with connection.store_reader(handle.path, None) as reader:
        snapshot = connection.SnapshotHandle(handle.path, reader, handle, own_reader=True)
        reader.execute("BEGIN")
        try:
            with preview.preview_store(root, snapshot):
                yield reader
        finally:
            reader.execute("ROLLBACK")


def page_pass_levels(root, conn, paths, cache=None):
    levels = {}
    for who in (owner_principal(surface="mcp"), EXTERNAL):
        with request_scope(who):
            operation = store_governance.OperationAuthorization(root, conn, mutation=False, cache=cache)
            try:
                levels[who.audience_id] = tuple(operation.projection_decision(path).level for path in paths)
            finally:
                operation.close()
    return levels


def _read_pass_in_another_process(root, paths, pipe):
    with pipe, library_scope(), closing(connection.open_reader(connection.store_path(root))) as conn:
        cache = store_governance.ReleaseCache(conn)
        while pipe.recv():
            conn.execute("BEGIN")
            try:
                kept = page_pass_levels(root, conn, paths, cache)
                fresh = page_pass_levels(root, conn, paths)
                pipe.send((kept, fresh))
            finally:
                conn.execute("ROLLBACK")


@pytest.mark.timeout(300)
def test_kept_and_fresh_views_agree_while_a_page_pass_runs(served, writer, monkeypatch):  # noqa: F811
    grow_rows(writer, 100, 1)
    settle_views(writer)
    restrict_external(served, "tags: [secret]")
    paths = collection_views(served)
    queue_page_pass(writer)
    context = multiprocessing.get_context("spawn")
    pipe, child_pipe = context.Pipe()
    child = context.Process(target=_read_pass_in_another_process, args=(served, paths, child_pipe))
    child.start()
    child_pipe.close()
    writer_cache = writer.handle.release_cache

    def check(conn, cache, *, reuses):
        decided = cache.view_decisions
        kept = page_pass_levels(served, conn, paths, cache)
        assert kept == page_pass_levels(served, conn, paths)
        if reuses:
            assert cache.view_decisions == decided
        return kept

    def check_readers(*, reuses):
        with beside(served, writer) as conn:
            local = check(conn, preview.bound_writer(served).handle.release_cache, reuses=reuses)
        pipe.send(True)
        assert pipe.poll(30), "the reader process did not answer"
        kept, fresh = pipe.recv()
        assert kept == fresh == local
        return local

    def check_writer(*, reuses):
        with writer.read_snapshot():
            return check(writer.connection, writer_cache, reuses=reuses)

    derive_pieces = rederive._derive_pieces

    def read_inside_the_batch(*args, **kwargs):
        result = derive_pieces(*args, **kwargs)
        assert writer.connection.in_transaction
        assert check_writer(reuses=False) == check_readers(reuses=True) == before
        return result

    try:
        before = check_writer(reuses=False)
        assert check_readers(reuses=False) == before
        assert check_writer(reuses=True) == check_readers(reuses=True) == before
        with monkeypatch.context() as during:
            during.setattr(rederive, "_derive_pieces", read_inside_the_batch)
            assert rederive.settle(served, writer, pages=1) == rederive.ADVANCED
            assert check_writer(reuses=True) == check_readers(reuses=True) == before
            assert rederive.settle(served, writer, pages=128) == rederive.DONE
        assert check_writer(reuses=True) == check_readers(reuses=True) == before
        # The repair of pages that an older build derived moves no view either.
        rederive.derive_again(served, writer, [path for path, in writer.connection.execute("SELECT path FROM store_pages")])
        assert check_writer(reuses=True) == check_readers(reuses=True) == before
    finally:
        with suppress(BrokenPipeError):
            pipe.send(False)
        pipe.close()
        child.join(15)
        if child.is_alive():
            child.terminate()
            child.join(5)
    assert child.exitcode == 0


@pytest.mark.timeout(300)
@pytest.mark.parametrize("policy_state", ["class", "blocked", "first-class-rule", "class, one page again"])
def test_a_page_pass_drops_kept_decisions_when_it_can_move_a_class(
        served, writer, monkeypatch, policy_state):  # noqa: F811
    source = "Knowledge Base/Sources/Tide Table.md"
    page_input = sensitivity_lineage._page_input

    def older_page_input(path, body):
        frontmatter, title = page_input(path, body)
        if path == source:
            frontmatter.pop("sensitivity")
        return frontmatter, title

    # Model an older derivation that missed a label in the stored bytes. The real pass must spread it to the row.
    with monkeypatch.context() as older:
        older.setattr(sensitivity_lineage, "_page_input", older_page_input)
        source_text = note(f"title: Tide Table\ntype: source\nexomem_id: {memory_refs.new_id()}\n{HEALTH}\n")
        write.commit(writer, put(source, source_text))
    with request_scope(owner_principal(surface="mcp")):
        writer.append_record(CID, item={"title": "Tide entry"}, item_key=row_key(100), sources=(source,), why="capture")
    settle_lineage(served, writer)
    settle_views(writer)
    row_id, path = writer.connection.execute(
        "SELECT row_id, view_path FROM item_rows WHERE item_key = ?", (row_key(100),),
    ).fetchone()

    def row_classes():
        return writer.connection.execute(
            "SELECT s.class FROM sensitivity_support s JOIN sensitivity_items i USING (item_id) WHERE i.key = ?",
            (sensitivity_lineage.row_key(row_id),),
        ).fetchall()

    cache = writer.handle.release_cache

    def writer_levels():
        with writer.read_snapshot():
            return page_pass_levels(served, writer.connection, (path,), cache)

    def beside_levels(*, fresh=False):
        with beside(served, writer) as conn:
            kept = None if fresh else preview.bound_writer(served).handle.release_cache
            return page_pass_levels(served, conn, (path,), kept)

    queue_page_pass(writer)
    if policy_state == "first-class-rule":
        assert not policy.load(served).class_scope_ids
        derive_pieces = rederive._derive_pieces

        def add_rule_during_batch(*args, **kwargs):
            result = derive_pieces(*args, **kwargs)
            restrict_external(served, HEALTH)
            return result

        with monkeypatch.context() as during:
            during.setattr(rederive, "_derive_pieces", add_rule_during_batch)
            assert rederive.settle(served, writer, pages=1) == rederive.ADVANCED
    elif policy_state == "blocked":
        assert writer_levels()[EXTERNAL.audience_id][0] >= egress.RELEASE_FLOOR
        restrict_external(served, HEALTH)
        scopes = policy.governance_root(served) / "scopes"
        (scopes / "secret (conflicted copy).yaml").write_bytes((scopes / "secret.yaml").read_bytes())
    else:
        restrict_external(served, HEALTH)
    loaded = policy.load(served)
    blocked = policy_state == "blocked"
    assert loaded.blocked == blocked
    assert bool(loaded.class_scope_ids) != blocked
    assert row_classes() == []

    before = writer_levels()
    assert before == beside_levels() == beside_levels(fresh=True)
    assert (before[EXTERNAL.audience_id][0] >= egress.RELEASE_FLOOR) != blocked
    decided = cache.view_decisions
    assert writer_levels() == before and cache.view_decisions == decided
    cache.last_drop = None
    if policy_state == "class, one page again":
        rederive.derive_again(served, writer, [source])
        assert cache.last_drop and "vault_store.rederive:derive_again" in cache.last_drop
    else:
        assert rederive.settle(served, writer, pages=128) == rederive.DONE
        assert cache.last_drop and "vault_store.rederive:settle" in cache.last_drop

    assert row_classes() == [("health",)]
    after = writer_levels()
    assert after == beside_levels() == beside_levels(fresh=True)
    assert after[EXTERNAL.audience_id] == (0,)


@pytest.mark.timeout(300)
def test_relation_changes_during_a_page_pass_keep_views_and_a_new_rule_applies_at_once(
        served, writer, monkeypatch):  # noqa: F811
    """A saved relation change starts the page pass, and a second one arrives while it runs. The batches after each
    leave every kept decision served. A rule that withholds a collection between two batches holds for the next read."""
    grow_rows(writer, 100, 3)
    restrict_external(served, "tags: [secret]")
    scope = served / "Knowledge Base/_Governance/scopes/secret.yaml"
    settle_views(writer)
    while rederive.settle(served, writer, pages=128) == rederive.ADVANCED:
        pass
    paths = collection_views(served)
    work = {path for path in paths if path.startswith("Knowledge Base/Records/Work/")}
    callers = {"owner": owner_principal(surface="mcp"), "restricted": EXTERNAL}
    projecting = projector.Projector(served, run=lambda work: work(writer))
    made = projection_decisions(monkeypatch)

    def admitted():
        with beside(served, writer):
            return {name: admit(served, who, paths, kept=True) for name, who in callers.items()}

    def save_relation(*keys):
        overlay = relation_registry.SPEC.overlay(served).relative_to(served).as_posix()
        write.commit(writer, put(overlay, (
            "schema_version: 1\nextensions:\n"
            + "".join(f"  x.{key}: {{parent: supports, description: Steadies a shelf}}\n" for key in keys)
        ).encode()))
        projecting.run_pass()

    def next_batch_decides_nothing_again(before):
        assert admitted() == before
        made.clear()
        assert rederive.settle(served, writer, pages=1) == rederive.ADVANCED
        assert admitted() == before
        assert not made, made

    save_relation("steadies")
    before = admitted()
    assert before["restricted"] & work, "the restricted caller reads the collection first"
    next_batch_decides_nothing_again(before)
    save_relation("steadies", "braces")
    next_batch_decides_nothing_again(before)

    scope.write_text(scope.read_text().replace("tags: [secret]", 'paths: ["Records/Work/**"]'))
    withheld = admitted()
    assert not withheld["restricted"] & work, "the read right after the rule withholds the collection"
    writer.handle.release_cache.clear()
    assert admitted() == withheld
    next_batch_decides_nothing_again(withheld)
    while (outcome := rederive.settle(served, writer, pages=128)) == rederive.ADVANCED:
        pass
    assert outcome == rederive.DONE
    kept = admitted()
    writer.handle.release_cache.clear()
    assert kept == withheld == admitted()


@pytest.mark.timeout(300)
def test_a_class_rule_added_during_a_page_batch_cannot_keep_stale_history(served, writer, monkeypatch):  # noqa: F811
    binary = "Knowledge Base/Notes/tide-chart.png"
    source = "Knowledge Base/Sources/Tide Chart.md"
    key = row_key(100)
    record_file(served, writer, binary)
    write.commit(writer, put(source, note(
        f'title: Tide Chart\ntype: source\nexomem_id: {memory_refs.new_id()}\nsources: ["[[{binary}]]"]\n',
    )))
    write.commit(writer, put("Knowledge Base/Notes/Tides.md", note("title: Tides\n", f"![[{binary}]]\n")))
    owner = owner_principal(surface="mcp")
    with request_scope(owner):
        writer.append_record(CID, item={"title": "Harbour entry"}, item_key=row_key(101), why="capture")
        writer.append_record(CID, item={"title": "Tide entry"}, item_key=key, sources=(source,), why="capture")
    settle_lineage(served, writer)
    manifest = writer._projection_manifest(CID)
    path = history.page_path(manifest, 1)
    with request_scope(owner), writer._mutation(reconcile=True):
        writer._pending_basis(path, CID, "history", 0)
    queue_page_pass(writer)

    def release_history(*, fresh=False):
        with beside(served, writer) as conn, request_scope(owner):
            cache = None if fresh else preview.bound_writer(served).handle.release_cache
            operation = store_governance.OperationAuthorization(served, conn, mutation=False, cache=cache)
            try:
                level = operation.projection_decision(path).level
                return level, operation.cache.view_hits
            finally:
                operation.close()

    derive_pieces = rederive._derive_pieces

    def add_rule_and_read_before_commit(*args, **kwargs):
        result = derive_pieces(*args, **kwargs)
        assert writer.connection.in_transaction
        restrict_external(served, HEALTH)
        with beside(served, writer) as conn:
            old_history = history.PageContext(conn, served, manifest)
            count = old_history.window(path).released_count
        assert count >= 2
        # Leave one event on the older page so it retires if the cited binary becomes unproven.
        monkeypatch.setattr(history, "MAIN_ENTRIES", count - 1)
        assert release_history()[0] >= egress.RELEASE_FLOOR
        level, hits = release_history()
        assert level >= egress.RELEASE_FLOOR and hits == 1
        return result

    monkeypatch.setattr(rederive, "_derive_pieces", add_rule_and_read_before_commit)
    assert rederive.settle(served, writer, pages=128) == rederive.DONE
    fresh, _ = release_history(fresh=True)
    assert fresh == 0, "pending lineage leaves too few events for an older page"
    assert release_history() == (fresh, 0), "the read must decide from the committed batch"


@pytest.mark.timeout(300)
def test_a_read_beside_serves_the_view_decisions_that_another_reader_kept_at_the_same_commit(
        served, writer, monkeypatch):  # noqa: F811
    """Defect: each read beside the store thread decided every collection view again, though no commit had
    landed since the last one, because it decided through a release cache that ended with its request. A
    context activation decided every collection manifest of the vault on each call.

    Two reads beside the store thread, on two connections at one commit: the second decides no view, and
    each caller's admission is the one that a fresh decision gives, the withheld views among them.
    """
    grow_rows(writer, 100, 3)
    settle_views(writer)
    restrict_external(served, "tags: [secret]")
    paths = collection_views(served)
    callers = {
        "owner": owner_principal(surface="mcp"),
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp"),
    }
    made = projection_decisions(monkeypatch)
    writer.handle.release_cache.clear()
    with beside(served, writer) as first:
        fresh = {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
        assert set(made) >= set(paths), "the first read decides every view"
        made.clear()
        with beside(served, writer) as second:
            assert second is not first
            kept = {name: admit(served, who, paths, kept=True) for name, who in callers.items()}
    assert not made, made
    assert kept == fresh
    assert kept["restricted"] < kept["owner"], "the restricted caller is withheld a view"


@pytest.mark.timeout(300)
def test_a_view_decision_kept_beside_the_store_thread_is_the_fresh_decision_after_each_change(
        served, writer, monkeypatch):  # noqa: F811
    """Defect: a view decision that one read beside the store thread kept is served to a later read on another
    connection after a change that moves it, so a caller's corpus admits a view that a fresh decision withholds.
    A connection's own data version cannot show such a change: each connection counts commits on its own.

    Each change lands between a read that keeps the decisions and a read on a new connection. That read's
    admission is the fresh one for each caller, and it decides again the views that the change can move. A
    change that moves a verdict moved one, or this test proves nothing.
    """
    grow_rows(writer, 100, 3)
    restrict_external(served, "tags: [secret]")
    scope = served / "Knowledge Base/_Governance/scopes/secret.yaml"
    policy_text = scope.read_text()
    # Two rows with current views: the store thread edits one, another process's writer the other.
    rows = {key: writer.append_record(CID, item={"title": key}, item_key=key, why="growth")
            for key in (row_key(200), row_key(201))}
    head = {"container": rows[row_key(201)]["after_container_hash"]}
    settle_views(writer)
    paths = collection_views(served)
    work = {path for path in paths if path.startswith("Knowledge Base/Records/Work/")}
    assert work and len(paths) > len(work), "views of another collection sit beside the Work views"
    callers = {
        "owner": owner_principal(surface="mcp"),
        "restricted": RequestPrincipal(audience_id=EXTERNAL.audience_id, surface="mcp"),
    }
    made = projection_decisions(monkeypatch)

    def admitted():
        with beside(served, writer):
            return {name: admit(served, who, paths, kept=True) for name, who in callers.items()}

    def fresh():
        writer.handle.release_cache.clear()
        return admitted()

    def edit_the_row_before_its_view():
        # A recorded commit of the store thread; the views tick has not written the row's view again yet.
        edit = writer.update_record(CID, item_key=row_key(200), changes={"title": "Edited"}, why="edit",
                                    expected_container_hash=head["container"],
                                    expected_item_version=rows[row_key(200)]["after_item_hash"])
        head["container"] = edit["after_container_hash"]

    def another_connection_records_a_commit():
        # Another process's writer edits the other row before its view: a commit that the store thread's release
        # cache never accounted.
        child = multiprocessing.get_context("spawn").Process(target=_edit_in_another_process, args=(
            dict(os.environ), served, row_key(201), "Edited elsewhere", head["container"],
            rows[row_key(201)]["after_item_hash"]))
        child.start()
        child.join(180)
        assert child.exitcode == 0

    def another_connection_changes_the_schema():
        # DDL writes no txns row and leaves the recorded schema version as it was.
        with closing(sqlite3.connect(connection.store_path(served), timeout=30)) as other, other:
            other.execute("CREATE TABLE kept_decision_probe(x)")

    events = (
        # (event, action, whether it moves a verdict, the views that the next read must decide again)
        ("edit a row before its view", edit_the_row_before_its_view, True, work),
        ("another connection records a commit on the collection", another_connection_records_a_commit, True, work),
        ("another connection changes the schema", another_connection_changes_the_schema, False, set(paths)),
        ("withhold the collection from the restricted audience",
         lambda: scope.write_text(policy_text.replace("tags: [secret]", 'paths: ["Records/Work/**"]')), True, set(paths)),
    )
    # A commit on the Work collection leaves the decisions of the other collection's views served.
    only_work = {"edit a row before its view", "another connection records a commit on the collection"}
    before = fresh()
    assert before["owner"] != before["restricted"], "each caller is withheld something different"
    for event, action, moves, again in events:
        assert admitted() == before, ("warm-up", event)
        action()
        made.clear()
        kept = admitted()
        decided_again = set(made)
        now = fresh()
        assert kept == now, event
        assert (now != before) == moves, (event, "the event must move a verdict, or a stale decision would pass")
        assert decided_again >= again, (event, "decided again", sorted(again - decided_again))
        assert event not in only_work or decided_again <= work, (event, sorted(decided_again - work))
        before = now


def hold_an_invalid_edit(root, store_writer, key):
    """The owner saves a value that the row's field refuses, and the views tick holds the edit in a view of its own.

    Returns the hold's id, the path of the held view and that view's bytes.
    """
    view = root / f"Knowledge Base/Records/Work/Items/{key}.md"
    view.write_bytes(view.read_bytes().replace(b"---\n", b"---\ncount: broken\n", 1))
    store_writer.reconcile_views()
    settle_views(store_writer)
    [(held, path)] = store_writer.connection.execute(
        "SELECT held_id, view_path FROM held_candidates WHERE code = 'VIEW_INVALID'").fetchall()
    return held, path, (root / path).read_bytes()


def decide_beside(root, store_writer, who, path, content):
    """One view's release level, decided in a new read beside the store thread for bytes read before the read."""
    with beside(root, store_writer), request_scope(who):
        snapshot = preview.bound_writer(root)
        with snapshot.read_snapshot():
            return snapshot._operation.projection_decision(
                path, content=content,
                manifest_for=lambda cid: snapshot._collection_manifest(snapshot._collection_row(cid))[0],
            ).level


def store_head(store_writer):
    return store_writer.connection.execute("SELECT txn_id, store_head_hash FROM txns ORDER BY txn_id DESC LIMIT 1").fetchone()


@pytest.mark.timeout(300)
def test_a_store_thread_write_that_records_no_commit_drops_the_view_decisions_kept_beside_it(
        served, writer, monkeypatch):  # noqa: F811
    """Defect: a view decision that a read beside the store thread kept outlives a store-thread write that writes
    no `txns` row, so a later read on another connection releases bytes that a fresh decision withholds. Such a
    write moves no store head, so only the store thread's drop of the kept decisions shows it to the reads.

    The owner discards a held edit: the hold is collection state that the store thread writes and removes with
    no recorded commit. A read that took the held view's bytes before the discard decides them after it.
    """
    grow_rows(writer, 100, 1)
    settle_views(writer)
    held, path, content = hold_an_invalid_edit(served, writer, row_key(100))
    owner = owner_principal(surface="mcp")
    made = projection_decisions(monkeypatch)
    assert decide_beside(served, writer, owner, path, content) > 0, "the owner reads the held view"
    made.clear()
    assert decide_beside(served, writer, owner, path, content) > 0
    assert not made, "a second read serves the kept decision"
    head = store_head(writer)
    writer.discard_held(CID, held=held, why="drop the broken edit")
    assert store_head(writer) == head, "the discard records no commit, so the stamp alone cannot show it"
    made.clear()
    assert decide_beside(served, writer, owner, path, content) == 0
    assert made == [path], "the read decides the discarded hold's view again"


@pytest.mark.timeout(300)
def test_a_read_that_begins_while_a_commit_is_in_flight_shares_only_what_the_commit_cannot_move(
        served, writer, monkeypatch):  # noqa: F811
    """Defect: a read beside the store thread begins after a store-thread COMMIT, before the store thread drops
    the kept decisions that the commit moved, and serves one of them. Or the other way: a commit that can move
    no view decision, such as a page save, stops each read that begins beside it from sharing any.

    A read on a new connection runs between each COMMIT and the store thread's drop. Beside a page save it
    serves the kept decision; beside the discard of a hold it decides the hold's view again, from the commit's rows.
    """
    grow_rows(writer, 100, 1)
    settle_views(writer)
    held, path, content = hold_an_invalid_edit(served, writer, row_key(100))
    owner = owner_principal(surface="mcp")
    made = projection_decisions(monkeypatch)
    finish = store_governance.ReleaseCache.finish
    armed, during = [], []

    def a_read_before_the_drop(cache, committed):
        if committed and armed and cache is writer.handle.release_cache:
            armed.clear()
            made.clear()
            during.append((decide_beside(served, writer, owner, path, content), list(made)))
        return finish(cache, committed)

    monkeypatch.setattr(store_governance.ReleaseCache, "finish", a_read_before_the_drop)
    released = decide_beside(served, writer, owner, path, content)
    assert released > 0
    armed.append(True)
    write.commit(writer, put("Knowledge Base/Notes/Tide.md", page("title: Tide\n")))
    assert during == [(released, [])], "a read beside a collection-free commit serves the kept decision"
    during.clear()
    armed.append(True)
    writer.discard_held(CID, held=held, why="drop the broken edit")
    assert during == [(0, [path])], "a read beside the discard decides the hold's view again"


@contextmanager
def store_without_background_commits(root, monkeypatch):
    # Scope and date-index batches invalidate kept decisions. These comparisons require two reads at one commit.
    monkeypatch.setattr(runtime.StoreServer, "_scopes_tick", lambda server: runtime.SCOPES_IDLE_SECONDS)
    monkeypatch.setattr(runtime.StoreServer, "_backfill_tick", lambda server: runtime.IMPORT_IDLE_SECONDS)
    with store_thread(root):
        yield


@pytest.mark.timeout(300)
def test_activation_log_distinguishes_kept_views_from_answers_replayed_within_one_call(
        stored, monkeypatch, tmp_path):  # noqa: F811
    """A session fetch can decide views where a turn replays them. Both used to look unmeasured off MCP."""
    import json

    from test_context_catalogue import _built
    from test_vault_store_served import call

    from evermatter import query_log

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(query_log, "_disabled", lambda: False)
    with store_without_background_commits(stored, monkeypatch):
        _built(stored).close()
        for turn in ("", "", "How did the lights change?"):
            packet = call(stored, "activate_context", turn=turn)
            assert packet["skills"]["state"] == "ready"
            assert "timings" not in packet
    rows = (tmp_path / "logs" / "activations.jsonl").read_text().splitlines()
    first, second, subject = [
        span["fields"] for row in rows for span in json.loads(row)["spans"] if span["name"] == "working_set.skills"
    ]
    # The listing compiles before every stage that reads the turn, so each call's skills span is its first reader
    # whether or not the turn names a subject: one store trip decides or serves the views, and its other pages replay.
    assert first["views_decided"] > 0 and first["store_reads"] > 0 and first["store_replays"] > 0
    assert first["views_kept"] == 0
    for later in (second, subject):
        assert later["views_kept"] > 0 and later["views_decided"] == 0
        assert later["store_reads"] > 0 and later["store_replays"] > 0


@pytest.mark.timeout(300)
def test_the_service_read_beside_its_store_thread_serves_the_view_decisions_an_earlier_read_kept(
        stored, monkeypatch):  # noqa: F811
    """Defect: each read that the service runs beside its store thread (`StoreServer.read_beside`) decides every
    collection view again, though no commit landed since the last read, so each context activation pays for
    every manifest of the vault.

    Two reads on the service's own read path: the second decides no view, serves every one that the first
    decided, and admits what the first admitted. The counts are the ones that the request ledger records.
    """
    paths = collection_views(stored)
    owner = owner_principal(surface="mcp")
    counts = (call_spans.VIEWS_DECIDED, call_spans.VIEWS_KEPT)
    with store_without_background_commits(stored, monkeypatch):
        server = runtime._server(stored)
        reads = []
        with request_scope(owner):
            for _ in range(2):
                with call_spans.meter(*counts) as measured:
                    admitted = server.read_beside(lambda: admit(stored, owner, paths, kept=True),
                                                  initial=None, progress=False)
                reads.append((admitted, dict(measured)))
    (fresh, first), (kept, second) = reads
    assert first[call_spans.VIEWS_DECIDED] >= len(paths), first
    assert second == {call_spans.VIEWS_DECIDED: 0, call_spans.VIEWS_KEPT: first[call_spans.VIEWS_DECIDED]}, second
    assert kept == fresh and fresh


@pytest.mark.timeout(300)
def test_a_request_that_fails_its_ownership_proof_keeps_no_view_decision(served, writer, monkeypatch):  # noqa: F811
    """Defect: a request decides its views under one ownership proof, and an export completes before it
    ends, so the proof fails when the request proves it again. The request's decisions stay kept, and a
    later request that meets the first binding again serves decisions read across the change.
    """
    paths = collection_views(served)
    owner = owner_principal(surface="mcp")
    made = projection_decisions(monkeypatch)
    subjects = store_governance.OperationAuthorization.projection_subjects
    expected = admit(served, owner, paths, kept=True)
    writer.handle.release_cache.clear()
    with pytest.MonkeyPatch.context() as coordinator:

        def export_meanwhile(operation, path, **options):
            if not made:
                complete_an_export(coordinator)
            return subjects(operation, path, **options)

        monkeypatch.setattr(store_governance.OperationAuthorization, "projection_subjects", export_meanwhile)
        made.clear()
        with pytest.raises(OpError, match="collection ownership is unavailable"):
            admit(served, owner, paths, kept=True)
        assert made, "the failed request decided views"
    monkeypatch.setattr(store_governance.OperationAuthorization, "projection_subjects", subjects)
    failed = set(made)
    made.clear()
    assert admit(served, owner, paths, kept=True) == expected
    assert failed <= set(made), "a view decided by the failed request is decided again"


@pytest.mark.timeout(300)
def test_a_restricted_client_never_reads_what_the_owners_save_admitted(vault, configured_boundary, monkeypatch):  # noqa: F811
    """Drill: the owner's save builds the corpus of every page and decides none; a connector client denied a
    scope then builds its corpus under the same bound writer, and the host changes the client's ceiling
    between its builds. The client's corpus admits only what a fresh decision admits for it, after each
    change."""
    config, authenticate = configured_boundary
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    limited = authenticate("limited")
    admitted = []
    real_admitted = egress.admitted

    def watched(keep, paths, **options):
        found = real_admitted(keep, paths, **options)
        if options.get("kept"):
            admitted.append((frozenset(paths), found))
        return found

    monkeypatch.setattr(egress, "admitted", watched)

    def corpus(who):
        admitted.clear()
        with request_scope(who):
            semantic_contract.build_corpus_context_with_census(vault)
        assert len(admitted) == 1, "the build admits its corpus once, from kept verdicts"
        pages, found = admitted[0]
        with request_scope(who):
            assert found == real_admitted(egress.restricted_release_filter(vault), pages), "kept is fresh"
        return pages, found

    def deny(scopes):
        data = json.loads(config.read_text())
        data["clients"][0]["denied_scope_ids"] = scopes
        config.write_text(json.dumps(data))

    with bound(vault):
        admitted.clear()
        with request_scope(owner_principal(surface="mcp")):
            owners = semantic_contract.build_corpus_context_with_census(vault)[0]
        assert {PUBLIC, PRIVATE} <= owners.pages.keys() and not admitted, "the owner is withheld nothing"
        _, first = corpus(limited)
        assert PUBLIC in first and PRIVATE not in first
        calls = decided_paths(monkeypatch)
        assert corpus(limited)[1] == first
        assert calls and not {PUBLIC, PRIVATE} & set().union(*calls), "the client's second build reads kept verdicts"
        denied = json.loads(config.read_text())["clients"][0]["denied_scope_ids"]
        # A client that writes its inbox stays fenced: it is denied the residual scope alone.
        deny([RESIDUAL])
        _, widened = corpus(limited)
        assert PRIVATE in widened, "the ceiling change must move a verdict, or a stale memo would pass"
        deny(denied)
        _, narrowed = corpus(limited)
        assert PRIVATE not in narrowed and narrowed == first
