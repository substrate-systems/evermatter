"""Domain-pack checks on a store-mode vault, where a committed page reaches the disk only when the projector runs."""

from __future__ import annotations

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import migrate_apply, vault  # noqa: F401

from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.domain_packs import collisions
from evermatter.vault_store import write


@pytest.fixture
def stored(vault):  # noqa: F811
    assert migrate_apply(vault) == 0
    return vault


def test_a_skill_page_only_the_store_holds_keeps_the_name_check_unproven(stored):
    # The disk shows no skill page, so a walk of the disk alone would call the name free and let a second skill take it.
    page = "Knowledge Base/Skills/reading-log/SKILL.md"
    with connection.open_writer(connection.store_path(stored), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(stored, handle), write.StoreChange(
            write.Origin.GOVERNED, "test",
            puts=(write.PagePut(page, b"---\nname: reading\ndescription: Help log reading.\n---\n\nLog a session.\n"),),
        ))
    assert not (stored / page).exists()

    names = collisions.live_skill_names(stored, ["reading"])

    assert names.checked is False
