"""The registry of the vault store file's tables: a table that joins the file needs a decision about its guard.

OpenSpec join-page-visibility-in-the-store, D9. Every pull request runs this module (`pr_guard_modules.txt`),
because a change anywhere that adds a table to the store file breaks it.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter.collection_store import connection
from evermatter.vault_store import store_guard


def test_every_table_of_a_migrated_store_has_a_registry_entry_and_a_new_one_fails_the_walk(stored, writer):  # noqa: F811
    """Defect: a table added to the store file with no decision whether the guard covers its pages."""
    path = connection.store_path(stored)
    with closing(connection.open_reader(path)) as reader:
        assert store_guard.unclassified(reader) == []
    with closing(sqlite3.connect(path)) as raw:
        raw.execute("CREATE TABLE a_table_with_no_entry(path TEXT)")
    with closing(connection.open_reader(path)) as reader:
        assert store_guard.unclassified(reader) == ["a_table_with_no_entry"]


def test_an_fts5_shadow_table_follows_its_virtual_table_and_never_vouches_for_an_unknown_one():
    """Defect: a shadow table that needs its own entry, or one that lets a new virtual table pass unnamed."""
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.execute("CREATE VIRTUAL TABLE unit_fts USING fts5(stemmed)")
        assert store_guard.unclassified(conn) == []
        conn.execute("CREATE VIRTUAL TABLE new_index USING fts5(stemmed)")
        assert store_guard.unclassified(conn) == ["new_index", "new_index_config", "new_index_content",
                                                  "new_index_data", "new_index_docsize", "new_index_idx"]


def test_each_excluded_table_names_its_reason_in_one_line():
    """Defect: an exclusion that says nothing, so the next reader cannot tell a decision from an oversight."""
    reasons = {name: entry.reason for name, entry in store_guard.REGISTRY.items() if isinstance(entry, store_guard.Excluded)}
    assert reasons and all(reason.strip() and "\n" not in reason for reason in reasons.values())
