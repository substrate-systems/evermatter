"""Which Python a service environment is built on, and whether its SQLite may serve the Rust save core.

The install scripts read `REQUEST` from this file and run it under a service's own interpreter, from a
checkout. It imports the standard library only, and works on every Python that a release supports.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path

#: uv's own build of 3.13.14 bundles SQLite 3.53.1. The scripts parse this line, so it stays one literal.
REQUEST = ">=3.13.14,<3.14"


def wal_reset_fixed(version_info: tuple[int, ...]) -> bool:
    """Whether a SQLite carries the fix of the WAL-reset bug (https://sqlite.org/wal.html, section 11).

    Without it, two processes that write or checkpoint at the same instant can, rarely, damage the store.
    """
    found = tuple(version_info)[:3]
    fixed_backport = {(3, 44): 6, (3, 50): 7}.get(found[:2])
    return found >= (3, 51, 3) or (fixed_backport is not None and found[2] >= fixed_backport)


def sqlite_of(python: str | Path) -> tuple[int, ...] | None:
    """The SQLite version that an interpreter loads, or None when it does not say."""
    try:
        result = subprocess.run(
            [str(python), "-I", str(Path(__file__).resolve())],
            check=False, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
        )
        return tuple(int(part) for part in result.stdout.split(".")) or None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


if __name__ == "__main__":
    print(sqlite3.sqlite_version)
    sys.exit(0 if wal_reset_fixed(sqlite3.sqlite_version_info) else 3)
