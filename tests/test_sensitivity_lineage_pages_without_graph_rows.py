"""A page keeps every class that its text gives it, wherever its text lives: search indexes no page in the trash and no
file that the store does not own, so their relations are in no graph row. And a page that moves takes its item along.

OpenSpec derive-sensitivity-lineage, "Lineage follows every change". The policy is the one of
`test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

from contextlib import contextmanager

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import (
    CLINIC,
    DIGEST,
    HEALTH,
    LABELLED,
    OPEN,
    OWNER,
    REVIEW,
    SUMMARY,
    UNLABELLED,
    back_off,
    cites,
    classes,
    delete,
    note,
    reads_as_fresh,
    retry_now,
    settle_lineage,
    settle_once,
    withheld_from_external,
)
from test_sensitivity_lineage_trailing_paths import OUTSIDE, finish_upgrade, move, named
from test_sensitivity_lineage_unindexed_bodies import not_indexed
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, kbdir, layout, semantic_units, sensitivity_classes
from evermatter.governance import store
from evermatter.governance.principal import request_scope
from evermatter.vault_store import derivation, projector, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

PLAIN = note("title: Harbour Walk\ntype: note\n")
SAVED = "title: Visit Summary\ntype: note\n"
LISTED = "## Relations\n\n- derived_from [[Notes/Clinic Visit]]\n"
IN_A_BLOCK = "## Finding\n- relations: derived_from: [[Notes/Clinic Visit]]\n\nThe visit went smoothly.\n"


def settled(root, bound):
    derivation.drain(root, bound)
    settle_lineage(root, bound)


def write_files(root, bound):
    """Write the store's pages to disk. A commit then removes a page whose file is there until the next run."""
    projector.Projector(root, run=lambda work: work(bound)).run_pass()


def item_at(bound, path):
    """The number of the item that the store holds for `path`, or None."""
    row = bound.connection.execute("SELECT item_id FROM sensitivity_items WHERE key = ?", (path,)).fetchone()
    return None if row is None else row[0]


def to_trash(root, bound, path):
    with request_scope(OWNER):
        commands.op_delete(root, path, confirm=True, force_orphan=True)
    (trashed,) = bound.connection.execute("SELECT path FROM store_pages WHERE path LIKE '%/_trash/%'").fetchone()
    return trashed


def move_page(root, bound, path):
    moved = "Knowledge Base/Notes/Spring/Clinic Visit.md"
    with request_scope(OWNER):
        commands.op_move_file(root, path, moved, update_wikilinks=False, allow_curated=True)
    return [moved]


def trash_and_recover(root, bound, path):
    trashed = to_trash(root, bound, path)
    yield trashed
    write_files(root, bound)
    with request_scope(OWNER):
        commands.op_recover_from_trash(root, trashed)
    yield path


@pytest.mark.parametrize("leave", [move_page, trash_and_recover])
def test_a_page_that_moves_leaves_no_item_at_its_old_path(served, writer, leave):  # noqa: F811
    """Defect: a page moves while its file is still on disk. Lineage reads that file as the old page, so it keeps an
    item there, and the page that cites the old name stays withheld after the owner takes the label off."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: cites("Visit Summary", "Notes/Clinic Visit"), OPEN: PLAIN})
    settle_lineage(served, writer)
    write_files(served, writer)
    item, place = item_at(writer, CLINIC), CLINIC
    assert item is not None and (served / CLINIC).is_file()

    for target in leave(served, writer, CLINIC):
        settled(served, writer)
        assert (item_at(writer, place), item_at(writer, target)) == (None, item), "the page takes its item along"
        assert classes(served, target) == ("health",)
        assert withheld_from_external(served, [SUMMARY, OPEN]) == {SUMMARY}
        place = target

    commit(writer, {place: UNLABELLED})
    settled(served, writer)
    assert withheld_from_external(served, [place, SUMMARY, OPEN]) == set()
    reads_as_fresh(served)


@pytest.mark.parametrize("waits", ["the old path", "the new path"])
def test_a_page_keeps_one_item_when_one_path_of_its_move_waits(served, writer, monkeypatch, waits):  # noqa: F811
    """Defect: a large save is derived in pieces, and a path that failed waits for its retry. The two paths of a move
    then come one after the other, and the first piece takes the page for one that was deleted."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: cites("Visit Summary", "Notes/Clinic Visit"), OPEN: PLAIN})
    settle_lineage(served, writer)
    moved = "Knowledge Base/Notes/Spring/Clinic Visit.md"
    late = CLINIC if waits == "the old path" else moved
    with not_indexed(monkeypatch):
        move(writer, CLINIC, moved)
    back_off(writer, late)
    settled(served, writer)
    assert withheld_from_external(served, [moved, SUMMARY, OPEN]) == {moved, SUMMARY}
    retry_now(writer, late)
    settled(served, writer)
    assert item_at(writer, CLINIC) is None
    assert withheld_from_external(served, [moved, SUMMARY, OPEN]) == {moved, SUMMARY}

    commit(writer, {moved: UNLABELLED})
    settled(served, writer)
    assert withheld_from_external(served, [moved, SUMMARY, OPEN]) == set()
    reads_as_fresh(served)


@pytest.mark.parametrize("body", [LISTED, IN_A_BLOCK], ids=["a list of relations", "a relation in a semantic block"])
def test_a_page_in_the_trash_keeps_the_classes_that_its_text_gives(served, writer, body):  # noqa: F811
    """Defect: a page holds a class only through a relation in its text. Once it is in the trash, the page that cites
    it is served."""
    restrict_external(served, HEALTH)
    commit(writer, {
        CLINIC: LABELLED, SUMMARY: note(SAVED, body), DIGEST: cites("Visit Digest", "Visit Summary"), OPEN: PLAIN,
    })
    settle_lineage(served, writer)
    write_files(served, writer)

    trashed = to_trash(served, writer, SUMMARY)
    settled(served, writer)
    assert classes(served, trashed) == ("health",)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(served)

    # The class follows the source while the page is in the trash, and stays when the page goes for good.
    commit(writer, {CLINIC: UNLABELLED})
    settled(served, writer)
    assert classes(served, trashed) == ()
    assert withheld_from_external(served, [DIGEST, OPEN]) == set()
    commit(writer, {CLINIC: LABELLED})
    delete(writer, trashed)
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(served)


def test_a_page_in_the_trash_that_cannot_be_parsed_holds_unknown_classes(served, writer, monkeypatch):  # noqa: F811
    """A tick must not stop at such a page, and must not take it for one that cites nothing."""
    restrict_external(served, HEALTH)
    commit(writer, {SUMMARY: note(SAVED), DIGEST: cites("Visit Digest", "Visit Summary"), OPEN: PLAIN})
    settle_lineage(served, writer)
    scan = semantic_units.scan_semantic_units

    def broken(markdown, *, path="", **options):
        if "/_trash/" in path:
            raise ValueError("the parser has a fault")
        return scan(markdown, path=path, **options)

    monkeypatch.setattr(semantic_units, "scan_semantic_units", broken)
    trashed = to_trash(served, writer, SUMMARY)
    settled(served, writer)
    assert classes(served, trashed) == (sensitivity_classes.UNKNOWN,)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}


def save_outside(root, bound, path):
    """A Markdown file that the store does not own cites the health page in its text."""
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_bytes(note("title: Harbour Log\ntype: note\n", LISTED))
    write.commit(bound, write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(path,)))


@pytest.mark.parametrize("path", OUTSIDE)
def test_a_file_that_the_store_does_not_own_keeps_the_classes_that_its_text_gives(served, writer, path):  # noqa: F811
    """Defect: search indexes no text of this file, so the page that cites it is served."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, DIGEST: cites("Visit Digest", path.removesuffix(".md")), OPEN: PLAIN})
    save_outside(served, writer, path)
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}


def test_a_migration_derives_the_indexed_files_that_the_store_does_not_own(vault):  # noqa: F811
    """Defect: the migration derived the pages of the store alone. No later sweep reads a file again whose index rows
    match it, so the page that cites the labelled file is served for good."""
    restrict_external(vault, HEALTH)
    for path, body in {
        OUTSIDE[0]: LABELLED, DIGEST: cites("Visit Digest", OUTSIDE[0].removesuffix(".md")), OPEN: PLAIN,
    }.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(body)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    assert withheld_from_external(vault, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(vault)


@contextmanager
def release_without_graphless_text(monkeypatch):
    """Derive as the release before this one: it read no text beside the graph rows, and it took the file that a move
    leaves on disk for the page."""
    derive = sensitivity_lineage.derive_pages

    def derive_pages(tx, root, paths, source, **options):
        def with_files(path):
            body = source(path)
            return (root / path).read_bytes() if body is None and (root / path).is_file() else body

        derive(tx, root, paths, with_files, **options)

    with monkeypatch.context() as earlier:
        earlier.setattr(sensitivity_lineage, "NAME_RULE", 2)
        earlier.setattr(sensitivity_lineage, "_lacks_graph_rows", lambda *_arguments: False)
        earlier.setattr(sensitivity_lineage, "derive_pages", derive_pages)
        yield


def test_an_update_hands_the_item_that_a_move_left_behind_to_the_page(served, writer, monkeypatch):  # noqa: F811
    """Defect: before the update a page moved, moved on to the trash and came back. The items at its earlier paths keep
    its class, so the page that cites one of them stays withheld after the owner took the label off. The old path of a
    page that was deleted keeps the class, as after every delete."""
    restrict_external(served, HEALTH)
    gone, kept = "Knowledge Base/Notes/Eye Test.md", "Knowledge Base/Archive/Eye Test.md"
    with release_without_graphless_text(monkeypatch):
        commit(writer, {
            CLINIC: LABELLED, gone: note(f"title: Eye Test\ntype: note\n{HEALTH}\n"),
            SUMMARY: cites("Visit Summary", "Notes/Clinic Visit"), REVIEW: cites("Visit Review", "Notes/Eye Test"),
            OPEN: PLAIN,
        })
        settled(served, writer)
        write_files(served, writer)
        (place,) = move_page(served, writer, CLINIC)
        move(writer, gone, kept)
        settled(served, writer)
        write_files(served, writer)
        delete(writer, kept)
        for _ in trash_and_recover(served, writer, place):
            settled(served, writer)
        assert item_at(writer, CLINIC) not in (None, item_at(writer, place))
        assert item_at(writer, gone) is not None
        commit(writer, {place: UNLABELLED})
        settled(served, writer)
        assert finish_upgrade(served, writer) == 0
        assert withheld_from_external(served, [place, SUMMARY, REVIEW, OPEN]) == {SUMMARY, REVIEW}

    assert finish_upgrade(served, writer) == 0
    assert (item_at(writer, CLINIC), item_at(writer, gone)) == (None, None)
    assert withheld_from_external(served, [place, SUMMARY, REVIEW, OPEN]) == {REVIEW}
    reads_as_fresh(served)


def test_an_update_derives_the_stored_pages_of_this_kind_again(served, writer, monkeypatch):  # noqa: F811
    """Defect: a page was in the trash before the update. No save and no pass reads its text again, so the page that
    cites it is served for good."""
    restrict_external(served, HEALTH)
    with release_without_graphless_text(monkeypatch):
        commit(writer, {
            CLINIC: LABELLED,
            SUMMARY: note(SAVED, LISTED),
            DIGEST: cites("Visit Digest", "Visit Summary"),
            REVIEW: cites("Visit Review", OUTSIDE[0].removesuffix(".md")),
            OPEN: PLAIN,
        })
        for path in OUTSIDE:
            save_outside(served, writer, path)
        settled(served, writer)
        assert finish_upgrade(served, writer) == 0
        trashed = to_trash(served, writer, SUMMARY)
        settled(served, writer)
        assert named(writer)
        assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == set()
        # A migration of the earlier release derived no file that the store does not own.
        with writer.handle.transaction() as tx:
            batch = sensitivity_lineage._Batch(tx)
            sensitivity_lineage._forget(batch, item_at(writer, OUTSIDE[0]))
            sensitivity_lineage._finish(batch)

    # The store thread stops after each batch. Until the last page has its classes, every filtering read asks to wait.
    monkeypatch.setattr(sensitivity_lineage, "NAME_ITEMS", 8)
    monkeypatch.setattr(sensitivity_lineage, "TICK_ITEMS", 2)
    owed = [[]]
    while not named(writer) or owed[-1]:
        with pytest.raises(store.LineageUnsettled):
            withheld_from_external(served, [OPEN])
        settle_once(served, writer)
        owed.append(sensitivity_lineage.page_debt(writer.connection, 100))
    most = max(owed, key=len)
    assert {trashed, *OUTSIDE} <= set(most), "the pages whose relations no graph row holds"
    assert not {CLINIC, DIGEST, REVIEW, OPEN} & set(most), "the graph holds the relations of every other page"
    left = [*range(len(most), 0, -2), 0]
    assert [len(pages) for pages in owed[-len(left):]] == left, "each batch reads two pages"

    settle_lineage(served, writer)
    assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == {DIGEST, REVIEW}
    reads_as_fresh(served)


def test_a_file_that_a_relayout_moves_before_the_update_read_it_is_read(served, writer, monkeypatch):  # noqa: F811
    """Defect: a revert takes back a move whose derivation failed, so it can move a file that the update still owes. The
    debt stayed at the old path, and no pass reads a file in a collection's folder again."""
    restrict_external(served, HEALTH)
    path = OUTSIDE[1]
    moved = path.removeprefix("Knowledge Base/")
    with release_without_graphless_text(monkeypatch):
        commit(writer, {CLINIC: LABELLED, DIGEST: cites("Visit Digest", path.removesuffix(".md")), OPEN: PLAIN})
        save_outside(served, writer, path)
        settled(served, writer)
        assert finish_upgrade(served, writer) == 0
        assert withheld_from_external(served, [DIGEST, OPEN]) == set()
    while not named(writer):
        settle_once(served, writer)
    assert path in sensitivity_lineage.page_debt(writer.connection, 100)

    with writer.handle.transaction() as tx:
        sensitivity_lineage.move_items(
            tx, {path: moved}, (),
            source=kbdir.Managed(layout.Layout.NESTED), destination=kbdir.Managed(layout.Layout.ROOT),
        )
    (served / moved).parent.mkdir(parents=True)
    (served / path).rename(served / moved)
    settle_lineage(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
