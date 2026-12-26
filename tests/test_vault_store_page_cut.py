"""A restricted caller's ranking reads only the pages that its view admits.

OpenSpec join-page-visibility-in-the-store, D8 and D9: a restricted `find` takes its pool and its
ranking statistics from the caller's named pages. The restricted answer must be the one that the
same caller gets once the withheld pages are deleted.
"""

# Imported fixtures are requested by each test's arguments.
# ruff: noqa: F811
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_graph_readers import write_pages
from test_vault_store_migration import (  # noqa: F401
    build_indexes,
    migrate_apply,
    stop_writer,
    vault,
)
from test_vault_store_read_surface import READ_INVOCATIONS
from test_vault_store_read_write import stored  # noqa: F401
from test_vault_store_readers import EXTERNAL, restrict_external
from test_vault_store_visibility_parity import delete_pages, external_answer
from test_vault_store_write_path import revision

from evermatter import semantic_contract, state_paths
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.governance import admitted_view
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.vault_store import derivation, governed_views, read, rederive, write

FIND = READ_INVOCATIONS["find"]
FIND_ARGUMENTS = {"query": "orchard pruning", "limit": 10, "rerank": False}
SECRET_TAG = "tags: [secret]\n"


def note(title, body, front=""):
    return f"---\ntitle: {title}\ntype: note\n{front}---\n\n{body}\n"


def store_vault(root, released, withheld):
    """The vault in store mode, with `withheld` hidden from the external caller."""
    write_pages(root, {**released, **withheld})
    restrict_external(root, 'tags: ["secret"]')
    build_indexes(root)
    assert migrate_apply(root) == 0


def test_a_restricted_find_answers_as_if_better_ranked_withheld_pages_were_absent(vault):
    """Each withheld page matches the query better than any released page. Admitted after
    ranking, they filled the pool and the reply was empty; admitted before it, the reply holds
    the released pages that a vault without the withheld ones gives, in the same order."""
    released = {
        f"Knowledge Base/Notes/Released/Released {n:03d}.md":
        note(f"Released {n:03d}", f"Orchard note {n} on pruning, quince variety {n}.")
        for n in range(30)
    }
    withheld = {
        f"Knowledge Base/Notes/Withheld/Withheld {n:03d}.md":
        note(f"Withheld {n:03d}", "Orchard orchard orchard pruning orchard.", SECRET_TAG)
        for n in range(60)
    }
    store_vault(vault, released, withheld)

    present = external_answer(FIND, vault, FIND_ARGUMENTS, None)
    delete_pages(vault, withheld)
    absent = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert len(present) == 10
    assert {hit["path"] for hit in present} <= released.keys()
    assert present == absent


def test_a_restricted_find_weighs_words_as_if_the_withheld_pages_were_absent(vault):
    """Among the released pages "pruning" is the rarer word, so the page that says it three
    times ranks first. The withheld pages each say "pruning" once: counted in the statistics,
    they made it the common word and put the "orchard" page first."""
    orchard, pruning = "Knowledge Base/Notes/Grove/Grove A.md", "Knowledge Base/Notes/Grove/Grove B.md"
    released = {
        orchard: note("Grove A", "Orchard orchard orchard pruning."),
        pruning: note("Grove B", "Orchard pruning pruning pruning."),
        "Knowledge Base/Notes/Grove/Grove C.md": note("Grove C", "Orchard ladder."),
        **{
            f"Knowledge Base/Notes/Harbour/Tide {n:02d}.md": note(f"Tide {n:02d}", f"Tide table {n} for the harbour.")
            for n in range(40)
        },
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Shears {n:02d}.md":
        note(f"Shears {n:02d}", f"Pruning shears {n} in the shed.", SECRET_TAG)
        for n in range(40)
    }
    store_vault(vault, released, withheld)

    present = external_answer(FIND, vault, FIND_ARGUMENTS, None)
    delete_pages(vault, withheld)
    absent = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert [hit["path"] for hit in present] == [pruning, orchard]
    assert present == absent


def test_a_restricted_find_keeps_its_answer_while_admission_rows_backfill(vault):
    """After an upgrade the owner pass backfills the admission rows that the page cut reads. In
    that window the caller's find takes the route it took before the cut, and finds alike."""
    released = {
        f"Knowledge Base/Notes/Grove/Grove {n}.md": note(f"Grove {n}", f"Orchard note {n} on pruning.")
        for n in range(3)
    }
    withheld = {
        f"Knowledge Base/Notes/Shed/Ledger {n}.md": note(f"Ledger {n}", f"Ledger page {n}.", SECRET_TAG)
        for n in range(5)
    }
    store_vault(vault, released, withheld)
    current = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        with handle.transaction() as tx:
            tx.execute("DROP TABLE page_admission")
            rederive._set(tx, rederive.OWNER_SCHEMA, "1")
    backfilling = external_answer(FIND, vault, FIND_ARGUMENTS, None)

    assert {hit["path"] for hit in current} == released.keys()
    # The window's reply also says that a background pass is checking the stored rows.
    assert backfilling["hits"] == current


def commit_page(root, path, text):
    """Commit one page post-migration and derive its rows, as the store thread would."""
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        bound = CollectionWriter(root, handle)
        write.commit(bound, write.StoreChange(
            write.Origin.GOVERNED, "page-cut restore test",
            puts=(write.PagePut(path, text.encode()),),
        ))
        derivation.drain(root, bound)


def backup_store(root, backup):
    """Copy the live store consistently, as an out-of-process backup would."""
    source = sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)
    try:
        target = sqlite3.connect(backup)
        try:
            source.backup(target)
        finally:
            target.close()
    finally:
        source.close()


def restore_store(root, backup):
    """Put the backup back over the live store file, keeping its inode and dropping its WAL."""
    store = connection.store_path(root)
    for suffix in ("-wal", "-shm"):
        Path(str(store) + suffix).unlink(missing_ok=True)
    store.write_bytes(backup.read_bytes())


def external_named_cut(root):
    """The external caller's named-page cut in one request snapshot."""
    with request_scope(EXTERNAL), read.request_snapshot(root):
        cut = read.page_cut(root, "named_pages")
        assert cut is not None
        return cut


def test_a_store_restored_out_of_process_reuses_no_kept_page_cut(vault, tmp_path):
    """The live store adds a visible page at one revision and its cut is kept. Restoring the
    backup and adding another visible page reaches the same revision, but the kept cut must not
    decide the second store: it lacks the page that the restored store now holds."""
    released = {"Knowledge Base/Notes/Grove/Orchard.md": note("Orchard", "Orchard notes.")}
    withheld = {"Knowledge Base/Notes/Shed/Ledger.md": note("Ledger", "Ledger page.", SECRET_TAG)}
    store_vault(vault, released, withheld)
    backup = tmp_path / "store-backup.sqlite"
    backup_store(vault, backup)
    peach = "Knowledge Base/Notes/Grove/Cache Peach.md"
    plum = "Knowledge Base/Notes/Grove/Cache Plum.md"

    commit_page(vault, peach, note("Cache Peach", "cachefruit"))
    diverged = revision(vault)
    first = external_named_cut(vault)
    assert peach in first.paths
    assert admitted_view._KEPT_CUTS

    before = os.stat(connection.store_path(vault))
    stop_writer()
    restore_store(vault, backup)
    after = os.stat(connection.store_path(vault))
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    commit_page(vault, plum, note("Cache Plum", "cachefruit"))
    assert revision(vault) == diverged
    restored = external_named_cut(vault)
    assert restored is not first
    assert plum in restored.paths
    assert peach not in restored.paths


ORCHARD = "Knowledge Base/Notes/Grove/Orchard.md"
CIDER = "Knowledge Base/Notes/Loft/Cider.md"


def loft_vault(root):
    """A store under a rule for another page. The Loft folder has a page with a link and a unit."""
    released = {
        ORCHARD: note("Orchard", "Orchard notes."),
        CIDER: note(
            "Cider",
            "Cider from the [[Orchard]].\n\n- [decision] press the [[Orchard]] apples\n\n"
            "## Relations\n\n- relates_to [[Orchard]]",
            "exomem_id: 5b0c2f0e-6d3a-4d57-9a51-3f1e8f0a7c21\n",
        ),
    }
    store_vault(
        root,
        released,
        {"Knowledge Base/Notes/Shed/Ledger.md": note("Ledger", "Ledger page.", SECRET_TAG)},
    )
    with (
        connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle,
        handle.transaction() as tx,
    ):
        tx.execute(
            "INSERT INTO store_unit_ids(id, parent_path, anchor) VALUES ('cider-unit', ?, 'press')",
            (CIDER,),
        )


def exclude_loft(root):
    access_file = root / "Knowledge Base" / "_access.yaml"
    access_file.write_text("excluded:\n  - Notes/Loft\n", encoding="utf-8")
    return access_file


def view_rows(root, principal):
    """Every row of every governed view, as `principal` reads them in one request."""
    with request_scope(principal), read.request_snapshot(root), read.snapshot(root) as snapshot:
        conn = snapshot.governed()
        return {view: sorted(map(repr, map(tuple, conn.execute(f"SELECT * FROM {view}"))))
                for view in sorted(governed_views.PUBLIC_VIEWS)}


def test_no_governed_view_gives_a_restricted_caller_a_row_of_an_excluded_page(vault):
    """The inner view decides the exclusion, so each view over it leaves the page out."""
    loft_vault(vault)
    owner, restricted = view_rows(vault, owner_principal()), view_rows(vault, EXTERNAL)
    exclude_loft(vault)

    def without_cider(rows):
        return [row for row in rows if "Loft/Cider" not in row]

    # The control: each view holds rows of the page while nothing excludes it. A page at full
    # release has no notice.
    assert {view for view, rows in restricted.items() if rows == without_cider(rows)} == {
        "notice_pages"
    }
    assert view_rows(vault, EXTERNAL) == {
        view: without_cider(rows) for view, rows in restricted.items()
    }
    assert view_rows(vault, owner_principal()) == owner


def test_a_kept_page_cut_answers_only_under_the_access_file_that_it_was_read_under(vault):
    """A cut kept before an exclusion must not serve the folder, nor hide it once that is gone."""
    loft_vault(vault)
    before = external_named_cut(vault)
    assert CIDER in before.paths
    access_file = exclude_loft(vault)
    shut = external_named_cut(vault)
    assert shut.paths == before.paths - {CIDER}
    assert external_named_cut(vault) is shut  # The filtered cut is kept across requests too.
    access_file.unlink()
    # With nothing excluded, the key is the one that it always was.
    assert external_named_cut(vault) is before


def test_an_exclusion_written_during_a_corpus_build_counts_with_the_next_request(vault):
    """The build holds the access rules that it read first, and a cut that is taken meanwhile is kept under them."""
    loft_vault(vault)
    cuts, real = [], semantic_contract._parse_page_state

    def parse(*args, **kwargs):
        if not cuts:
            exclude_loft(vault)
            cuts.append(read.page_cut(vault, "named_pages"))
        return real(*args, **kwargs)

    with pytest.MonkeyPatch.context() as patch, state_paths.resolution_scope():
        patch.setattr(semantic_contract, "_parse_page_state", parse)
        with request_scope(EXTERNAL), read.request_snapshot(vault):
            semantic_contract.build_corpus_context(vault)
    assert CIDER in cuts[0].paths
    with state_paths.resolution_scope():
        assert external_named_cut(vault).paths == cuts[0].paths - {CIDER}
    (vault / "Knowledge Base" / "_access.yaml").unlink()
    with state_paths.resolution_scope():
        assert external_named_cut(vault).paths == cuts[0].paths
