"""A copy of a page that a writer of records made: its text says nothing of the classes that the rows have."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager

import pytest
from test_collection_store_summary import sqlite_text
from test_collection_store_writer import CID, log_manifest_text, manifest_text
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_sensitivity_lineage import (
    CLINIC,
    DIGEST,
    HEALTH,
    LABELLED,
    OPEN,
    OWNER,
    SUMMARY,
    cites,
    note,
    reads_as_fresh,
    settle_lineage,
    withheld_from_external,
)
from test_sensitivity_lineage_pages_without_graph_rows import (
    PLAIN,
    downloads,
    release_without_graphless_text,
    settled,
    to_trash,
)
from test_sensitivity_lineage_trailing_paths import finish_upgrade
from test_sensitivity_lineage_unindexed_bodies import not_indexed
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_readers import restrict_external
from test_vault_store_scope_sets import commit
from test_vault_store_write_path import served  # noqa: F401

from evermatter import commands, memory_refs, record_formats, sensitivity_classes
from evermatter.collection_store import connection, preview, views
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance.principal import request_scope
from evermatter.vault_store import rederive, sensitivity_lineage, write

pytestmark = pytest.mark.timeout(240)

RECORDS = "Knowledge Base/Records"
ROW_ID = "00000000-0000-4000-8000-00000000c001"
#: Where a copy can lie: the trash, a file that the store does not own, an ordinary page, and a folder of the Records
#: layer that no collection has.
PLACES = ("Knowledge Base/_trash/2026-12-01", "Reference/Harbour", "Knowledge Base/Notes", f"{RECORDS}/Harbour")
#: A log that its owner wrote by hand. It has no mark that a writer of records made.
BY_HAND = note("title: Tide Log\ntype: note\n", "## 2026-12-01\n\n- height: 3\n")


#: The mark that a log has above each block.
MARK = f"<!-- exomem-record-id: {ROW_ID} -->"


@pytest.mark.parametrize(("fields", "body", "marked"), [
    ({}, f"## Walk\n{MARK}\n\n- height: 3\n", True),
    ({}, f"The writer puts `{MARK}` above each block.\n", False),
    ({}, f"```\n{MARK}\n```\n", False),
    ({}, f"```\n{MARK}\n```\n\n{MARK}\n", True),
    ({"type": "record", "collection_id": CID, "record_id": ROW_ID}, "", True),
    ({"type": "note", "collection_id": CID, "record_id": ROW_ID}, "", False),
    ({"type": "record", "collection_id": CID, "record_id": "the third"}, "", False),
    ({"type": "record", "record_id": ROW_ID}, "", False),
    ({record_formats.VIEW_STAMP_FIELD: "any"}, "", True),
], ids=["a block of a log", "a mark in a sentence", "a mark in an example", "a mark after an example", "a row's page",
        "another type", "no row identity", "no collection", "a view"])
def test_only_the_marks_of_the_writers_make_a_page_record_text(fields, body, marked):
    """An ordinary note that explains the format, or that uses the same field names, is no copy."""
    assert (record_formats.record_text(fields, body.encode()) is not None) == marked


def collection(bound, name, text, **fields):
    """A collection of the store with one row, without any class."""
    identity, page = memory_refs.new_id(), f"{RECORDS}/{name}/_collection.md"
    with request_scope(OWNER):
        bound.create_collection(
            page, text.replace(CID, identity).replace("title: Work", f"title: {name}"), why="fixture", scaffold=False,
        )
        bound.append_record(identity, item={"title": f"{name} one", **fields}, item_key=ROW_ID, why="fixture")
        views.drain_pending(bound)
    files = (bound.root / page).parent.rglob("*.md")
    refresh(bound, *(path.relative_to(bound.root).as_posix() for path in files))
    return identity, page


def refresh(bound, *paths):
    write.commit(bound, write.StoreChange(write.Origin.OUTSIDE_EDITOR, "outside refresh", refresh=paths))


def put(root, bound, files):
    """Save `files` as pages of the store, or as files that it does not own."""
    outside = {path: body for path, body in files.items() if not path.startswith(PLACES[0]) and "/Notes/" not in path}
    for path, body in outside.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(body)
    if pages := {path: body for path, body in files.items() if path not in outside}:
        commit(bound, pages)
    if outside:
        refresh(bound, *outside)


def copied(name, body):
    return {f"{place}/{name}.md": body for place in PLACES}


def test_a_copy_of_a_record_page_is_withheld(served, writer, monkeypatch):  # noqa: F811
    """Defect: a copy of a log, of a row's page or of a summary under another name held no class, so it was served with
    the text of rows that the store may withhold. A copy of a summary that keeps its identity takes the classes of the
    rows. A page that shows a mark as an example is no copy."""
    restrict_external(served, HEALTH)
    _, walks = collection(writer, "Walks", log_manifest_text(), details=[])
    _, visits = collection(writer, "Visits", manifest_text())
    summary, tides = collection(writer, "Tides", sqlite_text(manifest_text()))
    log = walks.replace("_collection", "Log")
    [(row,)] = writer.connection.execute(
        "SELECT view_path FROM item_rows WHERE view_path LIKE ?", (visits.replace("_collection.md", "%"),),
    ).fetchall()
    tides = (served / tides).read_bytes()
    marker = f"<!-- exomem-record-id: {ROW_ID} -->"
    assert marker in (served / log).read_text() and b"exomem_view:" in tides and summary.encode() in tides
    copies = {
        **copied("Walks backup", (served / log).read_bytes()),
        **copied("Walks before the store", note(
            "title: Walks\ntype: note\n", f"### One\n<!-- exomem-record-id: {memory_refs.new_id()} -->\n\n- Title: One\n",
        )),
        **copied("Visit one backup", (served / row).read_bytes()),
        **copied("Tides of another", tides.replace(summary.encode(), memory_refs.new_id().encode())),
        **copied("Tides backup", tides.replace(f"exomem_id: {summary}\n".encode(), b"")),
    }
    with_identity = copied("Tides moved", tides)
    examples = copied("How a log looks", note(
        "title: How a log looks\ntype: note\ncollection_id: walks\n", f"In a line: {marker}\n\n```\n{marker}\n```\n",
    ))
    by_hand = copied("Tide log backup", BY_HAND)
    in_layer = {path for path in {**with_identity, **examples, **by_hand} if path.startswith(RECORDS)}
    citers = {f"Knowledge Base/Notes/Citer {n}.md": path for n, path in enumerate([*copies, *examples])}
    commit(writer, {OPEN: PLAIN, SUMMARY: PLAIN, DIGEST: cites("Visit Digest", "Notes/Visit Summary"), **{
        citer: cites(f"Citer {n}", path.removesuffix(".md")) for n, (citer, path) in enumerate(citers.items())
    }})
    settled(served, writer)
    every = [row, *copies, *with_identity, *examples, *by_hand, *citers, OPEN]
    assert withheld_from_external(served, [OPEN, SUMMARY, DIGEST, *citers]) == set()
    with not_indexed(monkeypatch):
        commit(writer, {SUMMARY: (served / log).read_bytes()})
        assert withheld_from_external(served, [OPEN, SUMMARY, DIGEST]) == {SUMMARY, DIGEST}, "a note that becomes a copy"

    strays = {path for path in copies if path.startswith(RECORDS)}
    held = {*copies, *in_layer, *(citer for citer, path in citers.items() if path in copies and path not in strays)}
    put(served, writer, {**copies, **with_identity, **examples, **by_hand})
    assert held - in_layer <= withheld_from_external(served, every), "before the store derives them"
    settled(served, writer)
    # Where the store has the rows, a copy in the Records layer counts as unknown for what cites it too.
    known = {citer for citer, path in citers.items() if path in strays and "before the store" not in path}
    assert withheld_from_external(served, every) == held | known
    assert not any(downloads(served, path) for path in copies)
    digest = hashlib.sha256((served / log).read_bytes()).hexdigest()
    assert sensitivity_lineage.page_classes(served, log, digest) == (), "the log of the collection itself is no copy"
    reads_as_fresh(served)

    owner = sensitivity_lineage.figures(writer.connection)
    assert (owner["unreadable_labels"], owner["state"]) == (0, "settled")
    [reason] = sensitivity_lineage.explain(served, f"{PLACES[2]}/Walks backup.md")["reasons"]
    assert reason["because"] == "record_copy"


def test_a_page_that_a_collection_comes_to_keep_is_no_copy_any_longer(served, writer, monkeypatch):  # noqa: F811
    """Defect: a page derived before its collection was in the store stayed unknown for good."""
    restrict_external(served, HEALTH)
    identity, page = collection(writer, "Tides", sqlite_text(manifest_text()))
    walks, manifest = collection(writer, "Walks", log_manifest_text(), details=[])
    copy, log = f"{PLACES[0]}/Tides.md", manifest.replace("_collection", "Log")
    digest = hashlib.sha256((served / log).read_bytes()).hexdigest()
    commit(writer, {copy: (served / page).read_bytes(), OPEN: PLAIN})
    settled(served, writer)
    assert withheld_from_external(served, [page, copy, OPEN]) == set()
    with monkeypatch.context() as earlier:
        earlier.setattr(sensitivity_lineage, "_is_record_copy", lambda *given: given[1] in (page, copy, log))
        with writer.handle.transaction() as tx:
            tx.executemany(f"INSERT INTO {sensitivity_lineage.OWED}(key) VALUES (?)", [(page,), (copy,), (log,)])
        settle_lineage(served, writer)
        assert withheld_from_external(served, [page, copy, OPEN]) == {page, copy}
        assert sensitivity_lineage.page_classes(served, log, digest) == (sensitivity_classes.UNKNOWN,)
    with writer.handle.transaction() as tx:
        tx.executemany("DELETE FROM store_meta WHERE key = ?", [
            (sensitivity_lineage._LINKS_STAMP + collection_id,) for collection_id in (identity, walks)
        ])
    settle_lineage(served, writer)
    assert withheld_from_external(served, [page, copy, OPEN]) == set()
    assert sensitivity_lineage.page_classes(served, log, digest) == (), "no page of a log names its collection"


@pytest.mark.parametrize("deleted", ["the page", "its folder"])
def test_a_page_deleted_before_a_migration_keeps_its_earlier_path(served, writer, deleted):  # noqa: F811
    """Defect: only the placement beside a page in the trash tells where it was. A migration read the text alone, so the
    page that cites the old path was served."""
    restrict_external(served, HEALTH)
    page = CLINIC if deleted == "the page" else CLINIC.replace("/Notes/", "/Notes/Spring/")
    commit(writer, {page: LABELLED, DIGEST: cites("Visit Digest", page.removesuffix(".md")), OPEN: PLAIN})
    settled(served, writer)
    if deleted == "the page":
        to_trash(served, writer, page)
    else:
        with request_scope(OWNER):
            commands.op_delete(served, page.rpartition("/")[0], confirm=True, force_orphan=True, recursive=True)
    settled(served, writer)
    with writer.handle.transaction() as tx:
        # A migration builds the store from the files, so it knows no name of a removed page.
        tx.execute(f"DELETE FROM {sensitivity_lineage.RETIRED}")
        sensitivity_lineage.rebuild(tx, served)
    settled(served, writer)
    assert withheld_from_external(served, [DIGEST, OPEN]) == {DIGEST}


@contextmanager
def opened(root):
    """The store at `root` as its service holds it."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        token = preview._BOUND.set((root.resolve(), bound, False))
        try:
            yield bound
        finally:
            preview._BOUND.reset(token)


def test_an_update_serves_nothing_that_the_release_before_withheld(vault, monkeypatch):  # noqa: F811
    """Defect: a migration of the release before gave a file that the store does not own no item, so the file was withheld.
    The update derives it from its text, which served copies of logs with the text of the rows.

    What the update serves and the release before did not: the pages of collections whose rows have no class, and plain
    Markdown files that no writer of records made."""
    restrict_external(vault, HEALTH)
    folder, entry = f"{RECORDS}/Health/X3", f"{RECORDS}/Publications/Entries/entry-0-0.md"
    by_hand = (vault / folder / "Training Log.md").read_bytes()
    marked = note("title: Walks\ntype: note\n", f"### One\n<!-- exomem-record-id: {ROW_ID} -->\n\n- Title: One\n")
    copies = {
        **copied("Entry backup", (vault / entry).read_bytes()), **copied("Walks backup", marked),
        f"{folder}/Training Log backup.md": by_hand,
        f"{RECORDS}/Harbour/Training Log backup.md": by_hand,
        f"{RECORDS}/Harbour/Tides.md": BY_HAND,
    }
    plain, labelled = "Reference/Harbour/Walk.md", "Reference/Harbour/Visit.md"
    #: A page of a collection whose rows are in files: the text of each row states its classes.
    in_files = f"{RECORDS}/dataset/Walks.md"
    citer = {DIGEST: cites("Visit Digest", labelled.removesuffix(".md")), SUMMARY: cites("Visit Summary", plain[:-3])}
    for path, body in {**copies, **citer, in_files: marked, plain: PLAIN, labelled: LABELLED}.items():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_bytes(body)
    build_indexes(vault)
    every = sorted(path.relative_to(vault).as_posix() for path in vault.rglob("*.md")
                   if not any(part.startswith(".") for part in path.relative_to(vault).parts))
    collections = ("9ba8d1cf-d1e7-4309-95ae-cb28d7a6eea8", "5e9d1e2f-8f0a-4b6c-9d21-6f0f4a2b7c31")

    with release_without_graphless_text(monkeypatch), monkeypatch.context() as before:
        before.setattr(rederive, "page_domain", lambda *_given: "SELECT path FROM store_pages")
        before.setattr(sensitivity_lineage, "_is_record_copy", lambda *_given: False)
        before.setattr(sensitivity_lineage, "_strays", lambda *_given: set())
        assert migrate_apply(vault) == 0
        with opened(vault) as bound:
            with request_scope(OWNER):
                for identity in collections:
                    [(page,)] = bound.connection.execute(
                        "SELECT manifest_path FROM collections WHERE collection_id = ?", (identity,),
                    ).fetchall()
                    text = (vault / page).read_text().replace("\ntitle:", f"\n{HEALTH}\ntitle:", 1)
                    guards = bound.inspect_collection(identity)["lifecycle_guards"]
                    bound.revise_collection(identity, manifest_text=text, why="floor", **guards)
            settled(vault, bound)
            withheld = withheld_from_external(vault, every)
    assert withheld >= {plain, labelled, *(path for path in every if path.startswith(RECORDS))}

    with opened(vault) as bound:
        assert finish_upgrade(vault, bound) == 0
        after = withheld_from_external(vault, every)
        assert withheld - after == {
            plain, in_files, f"{RECORDS}/dataset/_collection.md", "Knowledge Base/Planning/Work/_collection.md",
            f"{RECORDS}/Work/_collection.md", f"{RECORDS}/Work/Items/Original.md",
            f"{RECORDS}/Work/Held/00000000-0000-4000-8000-000000000001.md",
        }
        assert {DIGEST, labelled, *copies} <= after
        assert not any(downloads(vault, path) for path in after)
        reads_as_fresh(vault)
