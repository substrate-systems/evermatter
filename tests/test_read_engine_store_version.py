"""The engine reads one version of the store, so a new version in Python must come with the engine's own."""
from __future__ import annotations

import re
from pathlib import Path

from evermatter.collection_store import schema

STORE = Path(__file__).resolve().parents[1] / "native/read-engine/src/store.rs"


def test_the_engine_reads_the_version_that_python_writes() -> None:
    """With another number the engine hands every read back, and nothing else says so."""
    assert re.findall(r"^const SCHEMA_VERSION: i64 = (\d+);$", STORE.read_text(encoding="utf-8"), re.M) == [str(schema.SCHEMA_VERSION)]
