"""A page keeps every class that its text gives it, wherever its text lives: search indexes no page in the trash and no
file that the store does not own, so their relations are in no graph row. And a page that moves takes its item along.

OpenSpec derive-sensitivity-lineage, "Lineage follows every change". The policy is the one of
`test_sensitivity_lineage.py`: it withholds `sensitivity: ["health"]` from the external caller.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import time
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
from test_sensitivity_lineage_trailing_paths import (
    OUTSIDE,
    SCAN,
    finish_upgrade,
    move,
    named,
    record_scan,
)
from test_sensitivity_lineage_unindexed_bodies import not_indexed
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import (
    commands,
    kbdir,
    layout,
    memory_refs,
    runtime_resources,
    semantic_units,
    sensitivity_classes,
    trash_metadata,
)
from evermatter import vault as vault_files
from evermatter.governance import egress, store
from evermatter.governance.principal import request_scope
from evermatter.relayout import store_change
from evermatter.vault_store import derivation, projector, read, rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(120)

LATER = "Knowledge Base/Notes/Visit Later.md"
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


def downloads(root, path):
    """Whether the external caller may download the file at `path`."""
    with request_scope(EXTERNAL):
        return egress.release_allows_download(root, path, principal=EXTERNAL)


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


@pytest.mark.parametrize("cited", ["its path", "an earlier path"])
@pytest.mark.parametrize("path", [*OUTSIDE, "Knowledge Base/_trash/2026-12-01/Clinic Visit.md"])
def test_a_migration_derives_each_page_that_search_does_not_read(vault, path, cited):  # noqa: F811
    """Defect: the migration derived the pages of the store alone. No later sweep reads a file again whose index rows
    match it, so the page that cites the labelled file is served for good. Search indexes the text of the first file,
    and only the identity index holds the second one. No index reads the page in the trash, so nothing but its text
    tells its earlier path."""
    restrict_external(vault, HEALTH)
    earlier = "Knowledge Base/Notes/Spring Visit.md"
    for file, body in {
        path: note(f"title: Clinic Visit\ntype: note\n{HEALTH}\nmoved_from:\n- {earlier}\n"),
        DIGEST: cites("Visit Digest", (path if cited == "its path" else earlier).removesuffix(".md")),
        OPEN: PLAIN,
    }.items():
        (vault / file).parent.mkdir(parents=True, exist_ok=True)
        (vault / file).write_bytes(body)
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
        earlier.setattr(sensitivity_lineage, "_text_alone", lambda *_arguments: False)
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
            for path in OUTSIDE:
                sensitivity_lineage._forget(batch, item_at(writer, path))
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
    assert not {CLINIC, DIGEST, REVIEW, OPEN} & set(most), "the graph holds the relations of these pages"
    generated = {path for (path,) in writer.connection.execute("SELECT path FROM store_pages WHERE path NOT LIKE '%.md'")}
    assert generated and not generated & set(most), "a page that is no Markdown states no relation"
    left = [*range(len(most), 0, -2), 0]
    assert [len(pages) for pages in owed[-len(left):]] == left, "each batch reads two pages"

    settle_lineage(served, writer)
    assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == {DIGEST, REVIEW}
    reads_as_fresh(served)

    # An earlier release writes lineage after a revert, so the pass starts again. This release derived all these pages.
    with writer.handle.transaction() as tx:
        tx.execute("UPDATE sensitivity_items SET content = content WHERE key = ?", (OPEN,))
    assert not named(writer)
    while not named(writer):
        settle_once(served, writer)
        assert sensitivity_lineage.page_debt(writer.connection, 100) == []
    assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == {DIGEST, REVIEW}


def test_an_update_after_a_revert_derives_again_what_the_older_release_removed(served, writer, monkeypatch):  # noqa: F811
    """Defect: the update owes the files that the store does not own. The older release finds their debt after a revert,
    reads the store alone and removes their items. It writes nothing else for an item without a class, so the store
    kept the naming proof, and a class that the files gain later reached no page that cites them."""
    restrict_external(served, HEALTH)
    citers = [DIGEST, REVIEW]
    commit(writer, {
        CLINIC: UNLABELLED, OPEN: PLAIN,
        **{citer: cites("Visit", path.removesuffix(".md")) for citer, path in zip(citers, OUTSIDE, strict=True)},
    })
    for path in OUTSIDE:
        save_outside(served, writer, path)
    settled(served, writer)
    with writer.handle.transaction() as tx:
        tx.executemany(f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", [(path,) for path in OUTSIDE])
    with monkeypatch.context() as older:
        older.setattr(sensitivity_lineage, "NAME_RULE", 0)
        older.setattr(sensitivity_lineage, "_name_rule_due", lambda _conn: False)
        older.setattr(sensitivity_lineage, "_text_alone", lambda *_arguments: False)
        older.setattr(sensitivity_lineage, "_owed_page_source",
                      lambda tx, root: sensitivity_lineage.stored_page_source(tx))
        settle_lineage(served, writer)
        assert [item_at(writer, path) for path in OUTSIDE] == [None, None]

    assert finish_upgrade(served, writer) == 0
    commit(writer, {CLINIC: LABELLED})
    settled(served, writer)
    assert withheld_from_external(served, [*citers, OPEN]) == set(citers)


@contextmanager
def unreadable(monkeypatch, *paths):
    """Each file of `paths` is there, and the system refuses to read it."""
    read_file = vault_files.read_disk_bytes_without_pinning

    def refuse(path):
        if any(path.as_posix().endswith(f"/{name}") for name in paths):
            raise PermissionError(13, "Permission denied", str(path))
        return read_file(path)

    with monkeypatch.context() as blocked:
        blocked.setattr(vault_files, "read_disk_bytes_without_pinning", refuse)
        yield


def time_passes(bound):
    """The files that could not be read have rested for long enough."""
    with bound.handle.transaction() as tx:
        tx.execute(
            f"UPDATE store_meta SET value = CAST(value AS INTEGER) - {sensitivity_lineage.UNREAD_WAIT_SECONDS} * 1000000000 "
            f"WHERE key LIKE '{sensitivity_lineage.UNREAD}%' OR key LIKE '{sensitivity_lineage.UNTOLD}%'",
        )


@pytest.mark.parametrize("found_by", ["a save", "a tick", "its first save"])
def test_a_file_that_cannot_be_read_counts_as_unknown(served, writer, monkeypatch, found_by):  # noqa: F811
    """Defects: the item of a file went when the file could not be read, so the page that cites it was served. Then one
    such file held back every filtering read. It is withheld with what cites it, and nothing waits for it. A file that is
    really gone leaves no item."""
    restrict_external(served, HEALTH)
    kept, other = sorted(OUTSIDE)
    commit(writer, {CLINIC: UNLABELLED, DIGEST: cites("Visit Digest", kept.removesuffix(".md")), OPEN: PLAIN})
    for path in OUTSIDE if found_by != "its first save" else (other,):
        save_outside(served, writer, path)
    settled(served, writer)
    item = item_at(writer, kept)
    assert (item is None) == (found_by == "its first save")
    assert withheld_from_external(served, [DIGEST, OPEN]) == set()
    with unreadable(monkeypatch, kept):
        if found_by == "a tick":
            with writer.handle.transaction() as tx:
                tx.executemany(f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", [(kept,), (other,)])
        else:
            save_outside(served, writer, kept)
            derivation.drain(served, writer)
        settle_lineage(served, writer)
        assert item_at(writer, kept) == item or item is None
        assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
        time_passes(writer)
        settle_lineage(served, writer)
        assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
    time_passes(writer)
    settle_lineage(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == set()
    commit(writer, {CLINIC: LABELLED})
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
    reads_as_fresh(served)

    (served / kept).unlink()
    write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(kept,)))
    settled(served, writer)
    assert item_at(writer, kept) is None
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}, "as after every delete"


def owe_the_trash(bound):
    with bound.handle.transaction() as tx:
        tx.execute(f"INSERT INTO {sensitivity_lineage.OWED}(key) SELECT path FROM store_pages WHERE path LIKE '%/_trash/%'")


def in_the_trash(number):
    return f"Knowledge Base/_trash/2026-12-01/walk-{number}.md"


@contextmanager
def derivation_fails_at(monkeypatch, path, error):
    derive = sensitivity_lineage._derive_page

    def derive_page(*given):
        derive(*given)
        if path in given:
            raise error

    with monkeypatch.context() as broken:
        broken.setattr(sensitivity_lineage, "_derive_page", derive_page)
        yield


def test_a_page_whose_derivation_raises_fails_alone(served, writer, monkeypatch, caplog):  # noqa: F811
    """Defect: one page raises. The debt of every page in its batch stays for ever, so every filtering read refuses."""
    restrict_external(served, HEALTH)
    broken = in_the_trash(3)
    commit(writer, {
        **{in_the_trash(number): PLAIN for number in range(6)},
        DIGEST: cites("Visit Digest", broken.removesuffix(".md")), OPEN: PLAIN,
    })
    settled(served, writer)
    owe_the_trash(writer)
    with derivation_fails_at(monkeypatch, broken, RuntimeError(f"no parse of {broken}")), caplog.at_level(logging.INFO):
        settle_lineage(served, writer)
    assert sensitivity_lineage.page_debt(writer.connection, 9) == []
    assert classes(served, broken) == (sensitivity_classes.UNKNOWN,)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}
    said = [record.getMessage() for record in caplog.records if record.name == sensitivity_lineage.log.name]
    assert len(said) == 1 and "RuntimeError" in said[0] and "walk-3" not in caplog.text

    commit(writer, {broken: note("title: Harbour Walk\ntype: note\n", "The pier was closed.\n")})
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == set()


def test_a_page_keeps_its_debt_when_storage_fails(served, writer, monkeypatch):  # noqa: F811
    """A full disk says nothing about the page. The pages before it stay derived, and reads refuse until it is."""
    restrict_external(served, HEALTH)
    broken = in_the_trash(3)
    commit(writer, {**{in_the_trash(number): PLAIN for number in range(6)}, OPEN: PLAIN})
    settled(served, writer)
    owe_the_trash(writer)
    with derivation_fails_at(monkeypatch, broken, sqlite3.OperationalError("database or disk is full")):
        for _ in range(2):
            with pytest.raises(ExceptionGroup):
                settle_once(served, writer)
        assert sensitivity_lineage.page_debt(writer.connection, 9) == [in_the_trash(number) for number in (3, 4, 5)]
        with pytest.raises(store.LineageUnsettled):
            withheld_from_external(served, [OPEN])
        said = f"The sensitivity of {broken} does not derive: database or disk is full."
        assert store_change.settle(writer) == said, "a relayout names the page that it waits for"
    settle_lineage(served, writer)
    assert classes(served, broken) == ()
    assert withheld_from_external(served, [OPEN]) == set()


def test_a_migration_goes_on_past_a_page_whose_derivation_raises(vault, monkeypatch):  # noqa: F811
    """The migration derives many pages at once. A page that raises there must not stop it. Defect: such a page answered
    to its path alone, so a page that cites it by its title, its identity or its earlier path was served."""
    restrict_external(vault, HEALTH)
    identity = memory_refs.new_id()
    citers = {
        SUMMARY: cites("Visit Summary", CLINIC.removesuffix(".md")),
        DIGEST: cites("Visit Digest", "Harbour Checkup"),
        REVIEW: note(f"title: Visit Review\ntype: note\nsources: ['{memory_refs.memory_ref(identity)}']\n"),
        LATER: cites("Visit Later", "Notes/Spring Visit"),
    }
    broken = note(f"title: Harbour Checkup\ntype: note\nexomem_id: {identity}\n"
                  "moved_from:\n- Knowledge Base/Notes/Spring Visit.md\n")
    for path, body in {CLINIC: broken, **citers, OPEN: PLAIN}.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(body)
    build_indexes(vault)
    with derivation_fails_at(monkeypatch, CLINIC, RuntimeError("one page")):
        assert migrate_apply(vault) == 0
    assert withheld_from_external(vault, [CLINIC, *citers, OPEN]) == {CLINIC, *citers}


def test_a_page_whose_names_cannot_be_read_stops_no_read(served, writer, monkeypatch, caplog):  # noqa: F811
    """Defect: the parser raises on the page, so its text tells no title. Its debt stayed, and its bytes never change, so
    every filtering read refused for good. The page keeps the names that it had."""
    restrict_external(served, HEALTH)
    broken = in_the_trash(3)
    commit(writer, {in_the_trash(number): PLAIN for number in range(6)} | {
        broken: note("title: Tide Table\ntype: note\n"), OPEN: PLAIN, DIGEST: cites("Visit Digest", "Tide Table"),
        REVIEW: cites("Visit Review", broken.removesuffix(".md")),
    })
    settled(served, writer)
    owe_the_trash(writer)
    parse = vault_files.parse_frontmatter

    def raises(text, **options):
        if "Tide Table" in text:
            raise RecursionError(f"no parse of {broken}")
        return parse(text, **options)

    with monkeypatch.context() as deep, caplog.at_level(logging.WARNING):
        deep.setattr(vault_files, "parse_frontmatter", raises)
        settle_lineage(served, writer)
        assert "RecursionError" in caplog.text and "walk-3" not in caplog.text
        assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == {DIGEST, REVIEW}
        with request_scope(OWNER):
            view = sensitivity_lineage.owner_view(served)
        assert (view["state"], view["unreadable_label_items"]) == ("settled", [broken])
    commit(writer, {broken: note("title: Tide Table\ntype: note\n", "The pier was closed.\n")})
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, REVIEW, OPEN]) == set()


def test_files_that_cannot_be_read_hold_nothing_back_and_the_owner_sees_them(served, writer, monkeypatch, caplog):  # noqa: F811
    """Defect: one batch tried every file that cannot be read, also when its time was over, every filtering read waited
    for all of them, and nothing told the owner which files they are."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, OPEN: PLAIN})
    settled(served, writer)
    files = [f"Reference/Tides/{number}.md" for number in range(8)]
    *broken, good = files
    (served / good).parent.mkdir(parents=True)
    for path in files:
        (served / path).write_bytes(PLAIN)
    with writer.handle.transaction() as tx:
        tx.executemany(f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", [(path,) for path in files])
    tried = []
    read_file = read.file_source
    monkeypatch.setattr(read, "file_source", lambda reader, root, path: (tried.append(path), read_file(reader, root, path))[1])

    def tick():
        """One batch whose time is over from the start; the files that it tried."""
        tried.clear()
        sensitivity_lineage.settle(served, writer, deadline=0.0)
        return list(tried)

    with unreadable(monkeypatch, *broken), caplog.at_level(logging.INFO):
        assert [tick() for _ in files] == [[path] for path in files], "one try in each batch, and no file twice"
        assert sensitivity_lineage.page_debt(writer.connection, 9) == []
        assert withheld_from_external(served, [OPEN]) == set()
        assert (tick(), sensitivity_lineage.pending(writer.connection, served)) == ([], rederive.IDLE)
        with request_scope(OWNER):
            view = sensitivity_lineage.owner_view(served)
        assert (view["state"], view["pages_unreadable"], view["unreadable_pages"]) == ("settled", 7, broken[:5])
        assert (view["unreadable_labels"], view["unreadable_label_items"]) == (0, [])
        said = sensitivity_lineage.owner_sentence(view)
        assert "7 files" in said and all(path in said for path in broken[:5]) and "and 2 more" in said
        with request_scope(EXTERNAL):
            assert sensitivity_lineage.owner_view(served) is None
        # They are tried again later, one batch at a time, and a relayout does not wait for that.
        time_passes(writer)
        assert not store_change._owes_derivation(writer.connection, served)
        assert (tick(), tick()) == ([broken[0]], [])
        assert "Tides" not in caplog.text
    # The file that waited longest comes first, so a repaired one gets its turn while the others stay broken.
    with unreadable(monkeypatch, *(path for path in broken if path != broken[2])):
        time_passes(writer)
        assert (tick(), tick()) == ([broken[1]], [])
        time_passes(writer)
        assert (tick(), tick(), tick()) == ([broken[2]], [broken[3]], [])
        # A clock that was set back leaves times in the future. Each is tried once, and no batch asks for the next at once.
        with writer.handle.transaction() as tx:
            tx.execute("UPDATE store_meta SET value = CAST(value AS INTEGER) + 86400000000000 "
                       f"WHERE key LIKE '{sensitivity_lineage.UNREAD}%'")
        ahead = []
        for _ in broken[1:]:
            ahead += tick()
            assert tick() == [], "the store thread rests"
            with writer.handle.transaction() as tx:
                tx.execute(f"UPDATE store_meta SET value = CAST(value AS INTEGER) - {sensitivity_lineage.UNREAD_WAIT_SECONDS}"
                           f" * 1000000000 WHERE key LIKE '{sensitivity_lineage.UNREAD}%' AND CAST(value AS INTEGER) <= ?",
                           (time.time_ns(),))
        assert ahead == [broken[number] for number in (4, 5, 6, 0, 1, 3)]
    # Once a batch reads what it tries, the next one goes on at once.
    time_passes(writer)
    assert [tick() for _ in range(7)] == [[broken[number]] for number in (4, 5, 6, 0, 1, 3)] + [[]]
    with request_scope(OWNER):
        view = sensitivity_lineage.owner_view(served)
    assert (view["pages_unreadable"], sensitivity_lineage.owner_sentence(view)) == (0, None)


@pytest.mark.parametrize("ends", [{"deadline": 0.0}, {"stop": lambda: True}], ids=["out of time", "a request waits"])
def test_a_batch_of_owed_pages_ends_by_time_and_derives_at_least_one(served, writer, ends):  # noqa: F811
    """Defect: a batch reads up to `TICK_ITEMS` pages in one transaction, also when each one is large."""
    commit(writer, {in_the_trash(number): PLAIN for number in range(4)})
    settled(served, writer)
    owe_the_trash(writer)
    for left in (3, 2, 1, 0):
        sensitivity_lineage.settle(served, writer, **ends)
        assert len(sensitivity_lineage.page_debt(writer.connection, 9)) == left


@pytest.mark.parametrize("place", ["the trash", *OUTSIDE])
@pytest.mark.parametrize("recorded", [True, False], ids=["a recorded scan", "a scan that no commit recorded"])
@pytest.mark.parametrize("before_the_update", [False, True])
def test_a_file_keeps_the_class_of_a_page_without_graph_rows_that_embeds_it(
    served, writer, monkeypatch, place, recorded, before_the_update,  # noqa: F811
):
    """Defect: no graph row says that a page in the trash, or a file that the store does not own, embeds the scan. The
    scan then holds no class and downloads, and the page that cites it is served. A scan without a record has no item,
    so each read takes its classes from the pages that embed it, and what cites it takes none."""
    restrict_external(served, HEALTH)
    labelled = note(f"title: Clinic Visit\ntype: note\n{HEALTH}\n", f"![[{SCAN}]]\n")
    record_scan(served, writer)
    if not recorded:
        with writer.handle.transaction() as tx:
            tx.execute("DELETE FROM store_binaries")

    def embed():
        commit(writer, {DIGEST: cites("Visit Digest", SCAN), OPEN: PLAIN})
        if place != "the trash":
            (served / place).parent.mkdir(parents=True, exist_ok=True)
            (served / place).write_bytes(labelled)
            write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(place,)))
            settled(served, writer)
            return place
        commit(writer, {CLINIC: labelled})
        settled(served, writer)
        write_files(served, writer)
        trashed = to_trash(served, writer, CLINIC)
        settled(served, writer)
        return trashed

    if before_the_update:
        with release_without_graphless_text(monkeypatch):
            page = embed()
            assert finish_upgrade(served, writer) == 0
            assert sensitivity_lineage.file_classes(served, SCAN) == ()
        assert finish_upgrade(served, writer) == 0
    else:
        page = embed()
    assert sensitivity_lineage.file_classes(served, SCAN) == ("health",)
    assert not downloads(served, SCAN)
    assert withheld_from_external(served, [DIGEST, OPEN]) == ({DIGEST} if recorded else set())
    if recorded:
        assert sensitivity_lineage.claims_naming_nothing(writer.connection, 9) == []
    reads_as_fresh(served)

    # The file follows the text of the page.
    plain = labelled.replace(f"![[{SCAN}]]".encode(), b"No scan.")
    if place == "the trash":
        commit(writer, {page: plain})
    else:
        (served / place).write_bytes(plain)
        write.commit(writer, write.StoreChange(write.Origin.GOVERNED, "outside refresh", refresh=(place,)))
    settled(served, writer)
    assert sensitivity_lineage.file_classes(served, SCAN) == ()
    assert downloads(served, SCAN)
    assert withheld_from_external(served, [DIGEST, OPEN]) == set()


@pytest.mark.parametrize("before", ["the update read it", "anything could read it"])
def test_a_file_that_a_relayout_moves_too_early_is_read_where_it_is_now(served, writer, monkeypatch, before):  # noqa: F811
    """Defect: a revert takes back a move whose derivation failed, so it can move a file that the update still owes. The
    debt stayed at the old path, and no pass reads a file in a collection's folder again. A file that could not be read
    would stay unknown for the same reason."""
    restrict_external(served, HEALTH)
    path = OUTSIDE[1]
    moved = path.removeprefix("Knowledge Base/")
    commit(writer, {CLINIC: LABELLED, DIGEST: cites("Visit Digest", path.removesuffix(".md")), OPEN: PLAIN})
    if before == "the update read it":
        with release_without_graphless_text(monkeypatch):
            save_outside(served, writer, path)
            settled(served, writer)
            assert finish_upgrade(served, writer) == 0
            assert withheld_from_external(served, [DIGEST, OPEN]) == set()
        while not named(writer):
            settle_once(served, writer)
        assert path in sensitivity_lineage.page_debt(writer.connection, 100)
    else:
        with unreadable(monkeypatch, path):
            save_outside(served, writer, path)
            settled(served, writer)
        time_passes(writer)

    with writer.handle.transaction() as tx:
        sensitivity_lineage.move_items(
            tx, {path: moved}, (),
            source=kbdir.Managed(layout.Layout.NESTED), destination=kbdir.Managed(layout.Layout.ROOT),
        )
    (served / moved).parent.mkdir(parents=True)
    (served / path).rename(served / moved)
    settle_lineage(served, writer)
    content = hashlib.sha256((served / moved).read_bytes()).hexdigest()
    assert sensitivity_lineage.page_classes(served, moved, content) == ("health",)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}


@pytest.mark.parametrize("waits", ["since its first save", "since its label", "at its old path only"])
def test_a_page_labelled_and_deleted_before_it_is_indexed_withholds_what_cites_it(
    served, writer, monkeypatch, waits,  # noqa: F811
):
    """Defect: the text of a page in the trash tells neither the path that it was deleted from nor a title that it had
    earlier. While the page waited, the pages that cite it by one of them were served."""
    restrict_external(served, HEALTH)
    asked = [DIGEST, SUMMARY, OPEN]
    commit(writer, {DIGEST: cites("Visit Digest", "Notes/Clinic Visit"), SUMMARY: cites("Visit Summary", "First Visit"),
                    OPEN: PLAIN})
    if waits != "since its first save":
        for title in ("First Visit", "Clinic Visit"):
            commit(writer, {CLINIC: note(f"title: {title}\ntype: note\n")})
    settled(served, writer)
    assert withheld_from_external(served, asked) == set()
    held = {DIGEST} if waits == "since its first save" else {DIGEST, SUMMARY}

    with not_indexed(monkeypatch):
        commit(writer, {CLINIC: LABELLED})
        assert withheld_from_external(served, asked) == held
        trashed = to_trash(served, writer, CLINIC)
        if waits == "at its old path only":
            with writer.handle.transaction() as tx:
                sensitivity_lineage.derive_pages(tx, served, [trashed], sensitivity_lineage._owed_page_source(tx, served))
                tx.execute("DELETE FROM store_derivation_queue WHERE path = ?", (trashed,))
        assert withheld_from_external(served, asked) == held
    settled(served, writer)
    assert withheld_from_external(served, asked) == held
    reads_as_fresh(served)


@pytest.mark.parametrize("fault", ["not JSON", "over the parser budget", "nested too deeply", "a busy parser budget",
                                   "a storage error"])
def test_a_placement_that_cannot_be_read_leaves_out_one_name_only(served, writer, monkeypatch, fault):  # noqa: F811
    """Defects: a placement over the parser budget kept the debt of its page, so every restricted read refused. A budget
    that was busy for one try left a page without a label unknown for good. The page lacks the path that it was deleted
    from, and nothing else. The owner sees such pages, and they are tried again."""
    restrict_external(served, HEALTH)
    commit(writer, {CLINIC: LABELLED, SUMMARY: PLAIN, DIGEST: cites("Visit Digest", "Notes/Clinic Visit"),
                    REVIEW: cites("Visit Review", "Clinic Visit"), OPEN: cites("Open", "Harbour Walk")})
    trashed = to_trash(served, writer, CLINIC)
    placement = served / f"{trashed}{trash_metadata.METADATA_SUFFIX}"
    told = json.loads(placement.read_text())
    settled(served, writer)
    asked = [trashed, SUMMARY, DIGEST, REVIEW, OPEN]
    assert withheld_from_external(served, asked) == {trashed, DIGEST, REVIEW}

    def rebuilt():
        with writer.handle.transaction() as tx:
            # A migration builds the store from the files, so it knows no name of a removed page.
            tx.execute(f"DELETE FROM {sensitivity_lineage.RETIRED}")
            sensitivity_lineage.rebuild(tx, served)
        settled(served, writer)
        return withheld_from_external(served, asked)

    def seen():
        with request_scope(OWNER):
            view = sensitivity_lineage.owner_view(served)
        assert (view["state"], view["pages_unreadable"], view["unreadable_labels"]) == ("settled", 0, 0)
        assert sensitivity_lineage.owner_sentence(view) is None, "it withholds nothing"
        return view["deleted_pages_without_origin"], view["deleted_without_origin"]

    assert seen() == (0, [])
    with monkeypatch.context() as broken:
        if fault == "a busy parser budget":
            broken.setattr(runtime_resources, "_preparation_bytes", runtime_resources.SEMANTIC_PREPARATION_BYTES)
        elif fault == "a storage error":
            def fails(*_given):
                raise OSError(5, "Input/output error")

            broken.setattr(trash_metadata, "_document", fails)
        else:
            placement.write_text({
                "not JSON": "{", "over the parser budget": json.dumps({**told, "pad": "x" * 1024 * 1024}),
                "nested too deeply": json.dumps(told)[:-1] + ', "pad": ' + "[" * 100_000 + "]" * 100_000 + "}",
            }[fault])
        assert rebuilt() == {trashed, REVIEW}
        assert seen() == (1, [trashed])
    placement.write_text(json.dumps(told))
    time_passes(writer)
    settled(served, writer)
    assert withheld_from_external(served, asked) == {trashed, REVIEW, DIGEST}
    assert seen() == (0, [])
