"""An error whose causes form a circle never stops the service that logs it."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
from sqlalchemy import text

from evermatter.cli_ops import OpError
from evermatter.collection_store import connection

_LOG_A_CIRCLE = """
import logging, sys
from pathlib import Path
import fastmcp
from evermatter.logging_config import configure_logging

configure_logging(Path(sys.argv[1]), process="server")
first, second = ValueError("the first"), KeyError("the second")
first.__cause__, second.__cause__ = second, first
try:
    raise first
except ValueError:
    logging.getLogger("fastmcp.server.server").exception("Error calling tool")
print("still here")
"""


def test_a_logged_circle_of_causes_ends(tmp_path: Path) -> None:
    done = subprocess.run([sys.executable, "-c", _LOG_A_CIRCLE, str(tmp_path)],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)

    assert done.stdout.strip() == "still here", done.stderr
    assert "the first" in done.stderr and "the second" in done.stderr


def test_a_refusal_by_the_store_closes_no_circle(tmp_path: Path, monkeypatch) -> None:
    """The library names the store's own error as the cause of its wrapper."""
    monkeypatch.setattr(connection, "BUSY_TIMEOUT_MS", 50)
    path = tmp_path / "store.sqlite"
    with connection.open_writer(path, lease_check=lambda: True) as writer:
        with closing(sqlite3.connect(path, isolation_level=None)) as other:
            other.execute("BEGIN IMMEDIATE")
            with pytest.raises(OpError) as held, writer.transaction():
                pass
        with pytest.raises(sqlite3.OperationalError) as wrong, writer.transaction():
            writer.execute(text("INSERT INTO nowhere VALUES (1)"))

    for refused in (held.value, wrong.value):
        assert refused.__cause__ is None and refused.__suppress_context__
    assert held.value.code == connection.STORE_BUSY and held.value.details["committed"] is False
