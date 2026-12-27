"""``test_hidden_folders_stay_out_of_search`` for a store-mode vault.

The store owns no page in a dot-named folder, so the importer's sweep reads such files from the disk. That is
where a foreign copy of a page entered the word index, the page list and the identity rows.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from test_hidden_folders_stay_out_of_search import (
    COPY,
    FOREIGN,
    KB,
    NOTE_COPY,
    PART,
    add_vectors,
    assert_a_save_says_that_search_leaves_the_page_out,
    assert_the_part_is_found,
    before_the_rule,
    found,
    vector_paths,
    write_pages,
)
from test_managed_collections_migration import coordinator_url as coordinator_url

from evermatter import file_watcher, memory_refs, move_file, reconcile
from evermatter import vault as vault_module
from evermatter.cli_ops import OpError
from evermatter.vault_store import importer

TABLES = (
    ("pages", "path"),
    ("wikilink_keys", "path"),
    ("semantic_units", "parent_path"),
    ("identities", "path"),
    ("graph_nodes", "path"),
)
# The store-mode vault and its writer are that suite's fixtures; a name here is how pytest finds them.
vault, stored, writer = read_write.vault, read_write.stored, read_write.writer
served = write_path.served


@pytest.fixture
def copied(stored: Path) -> Path:
    write_pages(stored)
    return stored


@pytest.fixture
def importing(copied: Path, writer) -> importer.Importer:
    return importer.Importer(copied, run=lambda work: work(writer))


def store_paths(root: Path, table: str, column: str = "path") -> set[str]:
    return {path for (path,) in read_write.rows(root, f"SELECT DISTINCT {column} FROM {table}")}


def test_store_mode_search_finds_the_part_page_and_not_the_foreign_copy(
    copied: Path, importing: importer.Importer
) -> None:
    importing.sweep()

    pages = store_paths(copied, "pages")
    assert PART in pages and not pages & set(FOREIGN)
    assert_the_part_is_found(copied)
    assert found(copied, "marlinspike") == set()


def test_the_store_mode_backfill_plan_leaves_out_the_foreign_copy(
    copied: Path, importing: importer.Importer
) -> None:
    importing.sweep()

    planned = memory_refs.backfill_ids(copied, dry_run=True)

    assert PART in planned["would_update"], "the plan reads the files that the store does not own"
    assert not {COPY, NOTE_COPY} & {*planned["would_update"], *(page["path"] for page in planned["skipped"])}


def test_a_store_mode_event_below_a_foreign_folder_indexes_nothing(
    copied: Path, importing: importer.Importer
) -> None:
    report = importing.import_paths([COPY, NOTE_COPY, PART])

    assert report.refreshed == [PART] and not report.unjudged
    assert not store_paths(copied, "pages") & set(FOREIGN)
    assert not store_paths(copied, "identities") & set(FOREIGN)


def test_a_store_mode_row_of_a_foreign_copy_is_no_answer_before_a_sweep_drops_it(
    copied: Path, importing: importer.Importer
) -> None:
    with before_the_rule(copied):
        importing.sweep()
    assert set(FOREIGN) <= store_paths(copied, "pages")

    assert found(copied, "marlinspike") == set()
    assert_the_part_is_found(copied)


@pytest.mark.parametrize("by_event", [False, True], ids=["sweep", "event"])
def test_a_store_mode_sweep_drops_the_rows_of_the_release_before(
    copied: Path, importing: importer.Importer, by_event: bool
) -> None:
    """The files have not changed since they were indexed: only the rule has."""
    with before_the_rule(copied):
        importing.sweep()
        for table, column in TABLES:
            assert set(FOREIGN) <= store_paths(copied, table, column), table
        assert set(FOREIGN) <= found(copied, "marlinspike")

    report = importing.import_paths([*FOREIGN, PART]) if by_event else importing.sweep()

    assert set(report.refreshed) == set(FOREIGN)
    for table, column in TABLES:
        assert not store_paths(copied, table, column) & set(FOREIGN), table
    assert PART in store_paths(copied, "pages") and PART in store_paths(copied, "identities")
    assert found(copied, "marlinspike") == set()
    assert_the_part_is_found(copied)
    assert importing.sweep().settled == 0, "the next sweep has nothing left to drop"
    assert all((copied / rel).is_file() for rel in FOREIGN), "the files stay"


def test_a_store_mode_reconcile_drops_the_vectors_of_the_release_before(served: Path) -> None:
    """The store's own vector pass leaves these rows alone: it judges only the pages that the store owns."""
    write_pages(served)
    add_vectors(served, PART, *FOREIGN)

    reconcile.reconcile(served)

    vectors = vector_paths(served)
    assert PART in vectors and not vectors & set(FOREIGN)


def test_the_store_mode_watcher_drops_the_rows_of_the_release_before(
    copied: Path, importing: importer.Importer
) -> None:
    """The comparison drops the store's rows, and the same pass drops the vectors that lie beside the store."""
    with before_the_rule(copied):
        importing.sweep()
        add_vectors(copied, PART, *FOREIGN)
        assert set(FOREIGN) <= store_paths(copied, "pages") and set(FOREIGN) <= vector_paths(copied)
    watcher = file_watcher.FileWatcher(copied, importer=importing)

    assert watcher._sweep_store() and watcher._sweep_store()

    for table, column in TABLES:
        assert not store_paths(copied, table, column) & set(FOREIGN), table
    vectors = vector_paths(copied)
    assert PART in vectors and not vectors & set(FOREIGN)
    assert not watcher._hidden_rows_may_remain, "the next pass does not ask again"
    assert all((copied / rel).is_file() for rel in FOREIGN), "the files stay"


def test_a_store_mode_save_below_a_hidden_folder_says_that_search_leaves_it_out(
    served: Path, writer
) -> None:
    """The reply names no tool, because `move_file` refuses the page; the way that it names works."""
    notice = vault_module.HIDDEN_FOLDER_NOTICE_IN_STORE
    assert "move_file" not in notice
    assert_a_save_says_that_search_leaves_the_page_out(served, notice)
    hidden, out = KB + "Notes/.tool-backups/Splice.md", KB + "Notes/Insights/Splice again.md"

    with pytest.raises(OpError, match="holds no record"):
        move_file.move_file(served, old_path=hidden, new_path=out)
    (served / hidden).rename(served / out)
    importer.Importer(served, run=lambda work: work(writer)).sweep()

    assert out in found(served, "strand")
