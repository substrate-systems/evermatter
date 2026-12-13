"""A store-mode catalogue folds every store write, also in a worker whose `kb` freshness registry is live.

A promoted standby's rebaseline seeds that registry from the disk, and in store mode nothing maintains it
afterwards. A fold that bridged its delta then read "nothing changed" for ever and stamped itself current.
"""

from __future__ import annotations

import test_vault_store_read_write as read_write
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import ALPHA, vault  # noqa: F401

from evermatter import context_catalogue as cc
from evermatter import freshness
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import read, write

stored = read_write.stored


def _save(root, summary: str) -> None:
    page = f"---\ntype: insight\nsummary: {summary}\n---\nBody.\n".encode()
    with connection.open_writer(connection.store_path(root), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(root, handle), read_write.put(ALPHA, page))


def _background_fold(root) -> None:
    """The scheduled pass, with the freshness key a request reads at its snapshot."""
    state, _catalogue, _unlisted = cc.ensure_unlisted(
        root, freshness_stamp=str(read.scope_triple(root, "kb")), fold=cc.FOLD_BACKGROUND
    )
    assert state == cc.READY


def _description(root) -> str:
    return next(entry for entry in cc.ContextCatalogue(root).entries() if entry.path == ALPHA).description


def test_a_store_write_reaches_the_catalogue_after_a_standby_made_the_kb_registry_live(stored, monkeypatch):  # noqa: F811
    monkeypatch.setattr(cc, "_managed", lambda: True)
    freshness.rebaseline(stored)  # what a promoted standby's warm runs
    assert freshness.is_live(stored, "kb")
    _background_fold(stored)  # builds the catalogue
    _save(stored, "First store write.")
    _background_fold(stored)  # the first fold of the process
    assert _description(stored) == "First store write."

    _save(stored, "Second store write.")
    _background_fold(stored)

    assert _description(stored) == "Second store write."
