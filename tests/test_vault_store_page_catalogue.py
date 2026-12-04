"""A store-mode vault's page catalogue is the store's own rows, so the file index's absence does not empty it.

Store mode never rebuilds the file index, so a lookup that waited on that file would say "not ready" forever:
a note read would ask its reader to read again for its photos, and the picture drain would never find a picture.
"""

from __future__ import annotations

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import (
    ALPHA,
    migrate_apply,
    vault,  # noqa: F401  (a file-mode vault with built indexes)
)

from exomem import lexstore


def test_a_store_mode_vault_without_its_file_index_still_tells_each_page_kind(vault):  # noqa: F811
    migrate_apply(vault)
    assert lexstore.store_rows_serve(vault)
    lexstore.lexical_path(vault).unlink()

    assert lexstore.page_file_types(vault, [ALPHA]) == {ALPHA: "note"}
    assert ALPHA in lexstore.paths_of_file_type(vault, "note", limit=100)
