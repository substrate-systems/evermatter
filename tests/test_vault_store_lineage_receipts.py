"""Check that deleted queue work cannot masquerade as a sensitivity input proof."""

from __future__ import annotations

import sqlite3
from contextlib import closing

from evermatter.vault_store import lineage_receipts
from evermatter.vault_store.derivation import BATCH_PAGES


def test_superseded_receipt_waits_for_all_transferred_work_after_reopen(tmp_path):
    database = tmp_path / "store.sqlite3"
    original = ("edited-source.md", 2)
    successor = ("edited-source.md", 4)
    latest = ("edited-source.md", 6)
    shared_lookup = ("other-source.md", 1)
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        lineage_receipts.create_schema(conn)
        lineage_receipts.track(conn, [original, successor, latest, shared_lookup])
        lineage_receipts.cover(conn, [(original, shared_lookup), (original, successor), (successor, latest)])
        lineage_receipts.finish_local(conn, [original, successor, latest])
        assert lineage_receipts.settle(conn)
        assert lineage_receipts.complete(conn, [latest])
        assert not lineage_receipts.complete(conn, [original])

    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert lineage_receipts.settle(conn)
        assert lineage_receipts.complete(conn, [successor])
        assert not lineage_receipts.complete(conn, [original])
        lineage_receipts.finish_local(conn, [shared_lookup])
        assert lineage_receipts.settle(conn)
        assert lineage_receipts.settle(conn)
        assert lineage_receipts.complete(conn, [original, successor, latest, shared_lookup])
        assert not lineage_receipts.complete(conn, [("edited-source.md", 5)])


def test_shared_coverage_settles_in_slices_while_independent_receipts_progress():
    with closing(sqlite3.connect(":memory:")) as conn, conn:
        conn.execute("PRAGMA foreign_keys = ON")
        lineage_receipts.create_schema(conn)
        shared_lookup = ("lookup-owner.md", 1)
        unrelated = ("different-source.md", 2)
        affected = [(f"source-{index:03}.md", 2) for index in range(BATCH_PAGES + 1)]
        lineage_receipts.track(conn, [shared_lookup, unrelated, *affected])
        lineage_receipts.cover(conn, [(required, shared_lookup) for required in affected])
        # Replaying a graph publication can see the same coverage again.
        lineage_receipts.cover(conn, [(affected[0], shared_lookup)])
        lineage_receipts.finish_local(conn, [shared_lookup, unrelated, *affected])

        assert lineage_receipts.settle(conn)
        assert lineage_receipts.complete(conn, [unrelated])
        assert not lineage_receipts.complete(conn, [affected[-1]])
        for _ in range(len(affected)):
            if not lineage_receipts.settle(conn):
                break
        assert lineage_receipts.complete(conn, affected)
