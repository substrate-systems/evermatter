"""A WAL that per-transaction connections leave in place still stays bounded."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from evermatter import sidecar_store


@pytest.mark.skipif(not hasattr(sqlite3, "SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE"), reason="requires SQLite close control")
def test_per_transaction_connections_keep_the_wal_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each connection that opens a file no other connection holds forgets what SQLite already copied back, so
    SQLite's automatic checkpoint never restarts the WAL; without its own owner the WAL grows with every commit."""
    monkeypatch.setattr(sidecar_store, "WAL_TRUNCATE_BYTES", 64 * 1024)
    database = tmp_path / "store.sqlite"
    with sqlite3.connect(database) as setup:
        setup.execute("PRAGMA journal_mode=WAL")
        setup.execute("CREATE TABLE receipts (body BLOB)")
    setup.close()
    wal = Path(f"{database}-wal")
    largest = 0
    for _ in range(300):
        conn = sidecar_store.skip_checkpoint_on_close(sqlite3.connect(database), database)
        conn.execute("PRAGMA synchronous=OFF")  # this test is about the WAL's size, not the commit's fsync
        with conn:
            conn.execute("INSERT INTO receipts VALUES (randomblob(4000))")
        conn.close()
        largest = max(largest, wal.stat().st_size if wal.exists() else 0)

    assert 64 * 1024 < largest < 2 * 64 * 1024, f"the WAL reached {largest} bytes"
    reader = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    assert reader.execute("SELECT count(*) FROM receipts").fetchone() == (300,)
    reader.close()
