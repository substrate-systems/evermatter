"""The engine reads only the versions of the store that it names, so a new version in Python must come with the engine's own."""
from __future__ import annotations

import re
from pathlib import Path

from evermatter.collection_store import schema

STORE = Path(__file__).resolve().parents[1] / "native/read-engine/src/store.rs"


def test_the_engine_reads_the_version_that_python_writes() -> None:
    """With another number the engine hands every read back, and nothing else says so."""
    named = re.search(r"^pub const STORE_SCHEMAS: \[&str; \d+\] = \[(.+)\];$", STORE.read_text(encoding="utf-8"), re.M)
    assert named is not None and f'"{schema.SCHEMA_VERSION}"' in named[1]
