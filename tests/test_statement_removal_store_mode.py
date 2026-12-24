"""Whole things go and stay in the same way when the record store holds the pages (OpenSpec forget-a-statement-everywhere)."""
# Imported fixtures are requested by the tests.
# ruff: noqa: F811
from __future__ import annotations

import io
import json

import test_vault_store_read_write as read_write
import test_vault_store_write_path as write_path
from statement_scan import is_done
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_bypass_writers import GAMMA, store_gamma
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_write_path import store_rows

from evermatter import delete_file, preserve, writer_lease
from evermatter.governance.principal import owner_principal, request_scope
from evermatter.statement_removal import bin_entries, originals, report
from evermatter.statement_removal.progress import Progress
from evermatter.statement_removal.wordings import Wordings
from evermatter.vault_store import projector, read

stored, writer, served = read_write.stored, read_write.writer, write_path.served
WORDS = Wordings(["Gamma", "Mira swims"])


def until_done(served, writer, part) -> list[report.Outcome]:
    """Call again after each pass of the projector, which removes the files of deleted pages."""
    for _ in range(4):
        with request_scope(owner_principal(surface="mcp")), writer_lease.active_manager().mutation_guard(served):
            outcomes = part()
        if is_done(outcomes):
            return outcomes
        projector.Projector(served, run=lambda work: work(writer)).run_pass()
    return outcomes


def test_a_bin_entry_of_a_stored_page_is_deleted_from_the_store_and_the_folder(served, writer) -> None:
    store_gamma(served)
    entry = delete_file.delete_file(served, path=GAMMA, confirm=True, force_orphan=True)
    projector.Projector(served, run=lambda work: work(writer)).run_pass()
    name = bin_entries.entry_id(entry.trash_path, WORDS)
    assert read.page_exists(served, entry.trash_path)

    until_done(served, writer, lambda: bin_entries.clean(served, WORDS, marked=[name], progress=Progress()))

    assert not read.page_exists(served, entry.trash_path)
    assert not (served / entry.trash_path).exists() and not (served / entry.trash_meta_path).exists()
    assert store_rows(served, "SELECT 1 FROM store_pages WHERE path = ?", entry.trash_path) == []


def test_a_saved_original_of_a_store_goes_with_its_page(served, writer) -> None:
    kept = preserve.preserve_stream(served, scope="Test", category="exports", filename="days.json",
                                    stream=io.BytesIO(json.dumps({"who": "Mira swims"}).encode()))
    assert read.page_exists(served, kept.sidecar_path)

    outcomes = until_done(served, writer, lambda: originals.clean(
        served, [kept.path], WORDS, marked={kept.path: True}, progress=Progress()))

    assert is_done(outcomes)
    assert not read.page_exists(served, kept.sidecar_path)
    assert not (served / kept.path).exists() and not (served / kept.sidecar_path).exists()
