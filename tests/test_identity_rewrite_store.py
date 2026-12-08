"""The identity rewrite and its rollback in a store-mode vault, where the store holds the pages.

A Cloud cell serves its vault in store mode, so the operator's run of the job commits each page in
the store, on the store thread. The Markdown file is only the store's projection.
"""

from __future__ import annotations

import pytest
from test_identity_rewrite import _Vault
from test_maintenance_job_yields_store_thread import _run_previewed_job
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_served import store_thread
from test_vault_store_write_path import store_rows

from evermatter import memory_refs
from evermatter import vault as vault_module
from evermatter.vault_store import read

pytestmark = pytest.mark.timeout(300)

LEGACY, CURRENT = b"exomem_id:", b"evermatter_id:"


def test_the_job_commits_in_the_store_and_its_rollback_restores_the_stored_pages(vault) -> None:  # noqa: F811
    """Catches a write that reaches the Markdown file behind the store's back, a page that the store
    refuses, or a catalogue row that keeps the page's text from before the rename."""
    notes = _Vault(vault)
    on_disk = notes.snapshot()
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    renamed = {notes.old, notes.both, notes.late, notes.sidecar}
    pages = [*renamed, notes.conflict, notes.new, notes.queried]

    with store_thread(vault):
        stored = {rel: read.owned_bytes(vault, rel) for rel in pages}
        assert stored == {rel: on_disk[rel] for rel in pages}, "migration keeps the bytes"

        rewrite = _run_previewed_job(vault, "rewrite-identity")

        assert (rewrite["state"], rewrite["receipt"]["committed"]) == ("completed", len(renamed))
        renamed_stored = {rel: read.owned_bytes(vault, rel) for rel in pages}
        for rel in (notes.old, notes.late, notes.sidecar):
            assert renamed_stored[rel] == stored[rel].replace(LEGACY, CURRENT, 1), rel
        assert CURRENT in renamed_stored[notes.both] and LEGACY not in renamed_stored[notes.both]
        assert {rel for rel in pages if renamed_stored[rel] != stored[rel]} == renamed
        files = {rel: (vault / rel).read_bytes() for rel in renamed}
        assert files == {rel: on_disk[rel] for rel in renamed}, "the store writes the file"
        # The file follows from the store: each renamed page waits in the projection queue.
        queued = dict(store_rows(vault, "SELECT path, operation FROM store_projection_queue"))
        assert {rel for rel in renamed if queued.get(rel) == "write"} == renamed
        # The catalogue rows describe the renamed text, not the text from before.
        identities = dict(store_rows(vault, "SELECT path, source_hash FROM identities"))
        assert {rel: identities[rel] for rel in renamed} == {
            rel: vault_module.content_hash(renamed_stored[rel].decode()) for rel in renamed
        }
        for name in ("old", "both", "late", "sidecar"):
            reference = f"exomem://memory/{notes.ids[name]}"
            assert memory_refs.resolve_identifier(vault, reference) is not None, name

        rollback = _run_previewed_job(vault, "rollback-identity")

        assert (rollback["state"], rollback["receipt"]["committed"]) == ("completed", len(renamed))
        for rel in (notes.old, notes.late, notes.sidecar):
            assert read.owned_bytes(vault, rel) == stored[rel], rel
