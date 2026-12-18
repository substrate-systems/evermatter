"""A store-mode read takes what changed from the store, not from file mode's freshness registry.

OpenSpec make-vault-store-canonical 3.2. The registered read surface records each freshness
witness that a store-mode read consults (`tests/test_vault_store_read_surface.py`); this file
holds the behaviour that a witness hid.
"""

from __future__ import annotations

from contextlib import closing

import pytest
from test_dataset_value_search import ACCOUNT, PROFILE, _find, _paths, _preserve
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401
from test_vault_store_read_write import put

from evermatter import commands, dataset_values, find, freshness, lexstore
from evermatter.collection_store import connection
from evermatter.collection_store.writer import CollectionWriter
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(300)


def test_a_store_commit_to_another_page_makes_the_next_search_read_no_dataset_card(vault, monkeypatch):  # noqa: F811
    """A store-mode vault has no freshness registry to name what a commit changed. Without the
    store's audit trail every commit moves the projection key and the next search reads every
    dataset card again."""
    first = _preserve(vault, "supplier-profile.json", PROFILE)
    _preserve(vault, "carrier-profile.json", PROFILE.replace(b"Brightwater", b"Northgate"))  # a card no write touches
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    find.clear_cache()
    assert first.path in _paths(_find(vault, ACCOUNT))

    card_reads = []
    original_qualify = dataset_values._qualify

    def counted_qualify(vault_root, paths):
        paths = list(paths)
        card_reads.extend(paths)
        return original_qualify(vault_root, paths)

    monkeypatch.setattr(dataset_values, "_qualify", counted_qualify)
    card = first.sidecar_path
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        write.commit(writer, put(
            "Knowledge Base/Notes/Insights/Unrelated.md",
            b"---\ntype: insight\n---\n\nAn unrelated insight.\n",
        ))
        assert first.path in _paths(_find(vault, ACCOUNT))
        assert card_reads == [], "a commit that touched no card read the cards again"

        # A changed card is read again and drops the value it no longer vouches for.
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as reader:
            (body,) = reader.execute("SELECT body FROM store_pages WHERE path = ?", (card,)).fetchone()
        changed = body.replace(b"inspection_status: ready", b"inspection_status: invalid_data")
        assert changed != body
        write.commit(writer, put(card, changed))
    assert first.path not in _paths(_find(vault, ACCOUNT))
    assert card_reads == [card]


def test_an_edit_on_disk_to_a_card_that_the_store_does_not_own_reaches_the_next_search(vault):  # noqa: F811
    """The store's audit trail names only the pages it owns. A dataset card outside them changes on disk with no
    audit row, so a search that rereads only the audited cards serves the card it read before."""
    first = _preserve(vault, "supplier-profile.json", PROFILE)
    outside = "Exports/supplier-profile.json"
    (vault / "Exports").mkdir()
    (vault / outside).write_bytes((vault / first.path).read_bytes())
    card = (vault / first.sidecar_path).read_bytes().replace(first.path.encode(), outside.encode())
    (vault / f"{outside}.md").write_bytes(card)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    find.clear_cache()

    def found():
        hits = commands.op_find(vault, query=ACCOUNT, mode="keyword", graph=False, limit=15, scope="vault")
        return _paths(hits["hits"] if isinstance(hits, dict) else hits)

    assert outside in found()
    changed = card.replace(b"inspection_status: ready", b"inspection_status: invalid_data")
    assert changed != card
    (vault / f"{outside}.md").write_bytes(changed)
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        write.commit(CollectionWriter(vault, handle), put(
            "Knowledge Base/Notes/Insights/Unrelated.md",
            b"---\ntype: insight\n---\n\nAn unrelated insight.\n",
        ))
    assert outside not in found()


def test_a_store_mode_vault_with_no_seeded_registry_still_counts_its_page_domains(vault):  # noqa: F811
    """A store-mode watcher seeds no freshness registry. A count that asks the registry for its
    checkpoint then reports the vocabulary's use as unavailable on every store-mode vault."""
    _preserve(vault, "supplier-profile.json", PROFILE)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    freshness.clear()  # the registry a store-mode service starts with: never seeded

    counts = lexstore.get_store(vault).page_axis_counts("domain")

    assert counts is not None, "the store's own rows were declined for want of a file registry"


def test_a_kind_whose_only_page_still_derives_is_not_counted_as_unused(vault, monkeypatch):  # noqa: F811
    # A zero here would let a registry edit remove a kind that a saved page uses.
    from test_vault_store_rederive import commit_source_kinds

    from evermatter.vault_store import derivation

    first = _preserve(vault, "supplier-profile.json", PROFILE)
    build_indexes(vault)
    assert migrate_apply(vault) == 0
    freshness.clear()
    find.clear_cache()
    folder = first.sidecar_path.rsplit("/", 1)[0]
    with connection.open_writer(connection.store_path(vault), lease_check=lambda: True) as handle:
        writer = CollectionWriter(vault, handle)
        commit_source_kinds(writer, {"ship-log": "Ship log"})
        derivation.drain(vault, writer)
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as reader:
            (body,) = reader.execute(
                "SELECT body FROM store_pages WHERE path = ?", (first.sidecar_path,)
            ).fetchone()
        with monkeypatch.context() as patch:
            patch.setattr(derivation, "SLICE_SECONDS", 0)
            write.commit(writer, put(f"{folder}/ship-profile.json.md", body.replace(b"dataset-export", b"ship-log")))

        assert lexstore.get_store(vault).page_axis_counts("source_kind") is None

        derivation.drain(vault, writer)
        assert lexstore.get_store(vault).page_axis_counts("source_kind").get("ship-log") == 1
