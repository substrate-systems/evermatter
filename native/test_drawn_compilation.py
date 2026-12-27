"""Prove the drawer of notes to prepare on an invented vault: the engine answers what it draws, as Python does.

Run it as the page-read parity test: ``PYTHONPATH=tests:benchmarks:native pytest -p conftest native/test_drawn_compilation.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import os
import random
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest
from read_conformance import drawn_compilation
from read_conformance.drawn_reviews import KINDS
from test_audit_indexes_parity import side  # noqa: F401 - the fixture is used by name
from test_drawn_audit import Asked, unwritten
from test_read_page_parity import (  # noqa: F401 - the fixtures are used by name
    built_engine,
    coordinator_url,
    engine,
    release,
    runtime_dir,
)
from test_review_parity import page
from test_search_parity import serving

from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(400)

KIND = KINDS["compilation"]
#: How many of the drawn requests both sides answer here.
COUNT = 40
IDENTITY = "0f8fad5b-d9cb-469f-a165-70867728950e"


def first(seed: int, count: int, vault: Path, store: Path) -> list[dict]:
    return list(itertools.islice(KIND.draw(random.Random(seed), vault, store), count))


def test_a_seed_gives_the_same_requests_and_enough_of_them(tmp_path):
    """Catches a drawer that repeats itself, that leaves out a way to name a Source, and one that keeps or changes the store."""
    store = tmp_path / "Plum shelf.sqlite"
    with closing(sqlite3.connect(store)) as link, link:
        link.execute("CREATE TABLE store_pages (path TEXT, frontmatter_json TEXT)")
        assert first(7, 9, tmp_path, store) == [], "a store without a Source"
        link.executemany("INSERT INTO store_pages VALUES (?, ?)", [
            *((f"Sources/Notes/Quince {at}.md", json.dumps({"title": f"Medlar {at}", "evermatter_id": IDENTITY})) for at in range(6)),
            ("Sources/Notes/Untitled.md", None), ("Shelf/Damson.md", json.dumps({"title": "Damson"}))])
    held = hashlib.sha256(store.read_bytes()).digest()
    many = first(7, 5000, tmp_path, store)
    assert many == first(7, 5000, tmp_path, store) != first(8, 5000, tmp_path, store)
    assert len({json.dumps(args, sort_keys=True) for args in many}) == len(many) >= 1000
    assert {len(args["sources"]) for args in many} == set(range(1, drawn_compilation.MOST + 1))
    assert {"suggested_title" in args for args in many} == {True, False}
    named = {name for args in many for name in args["sources"]}
    assert {"Sources/Notes/Quince 0.md", "[[Sources/Notes/Quince 0]]", "Medlar 0", "Untitled", f"evermatter://memory/{IDENTITY}"} <= named
    assert not any("Damson" in name for name in named)
    assert hashlib.sha256(store.read_bytes()).digest() == held and [path.name for path in tmp_path.iterdir()] == [store.name]
    requests = KIND.draw(random.Random(7), tmp_path, store)
    next(requests)
    if Path("/proc/self/fd").is_dir():
        opened = {os.readlink(link) for link in Path("/proc/self/fd").iterdir() if link.is_symlink()}
        assert str(store) not in opened


def test_the_drawer_holds_no_name_of_a_vault():
    """Catches a path or a title in the drawer, which goes to a public repository."""
    text = Path(drawn_compilation.__file__).read_text(encoding="utf-8")
    assert "Knowledge Base" not in text and ".md\"" in text


def test_the_drawn_requests_are_answered_as_python_answers_them(side):  # noqa: F811
    """Catches an entry of the table without a part of the frame, and a call of Python that writes."""
    async def scenario() -> Counter:
        async with serving() as client:
            await side.opened(client)
            await side.write({
                **{f"Sources/Notes/{name} notes.md": page(f"{name} notes", f"The {name.lower()} tree fruits late.\n", type="source",
                                                          source_type="article", captured="2026-01-02")
                   for name in ("Quince", "Medlar", "Damson", "Sorrel", "Fennel", "Lovage")},
                "Shelf/Orchard.md": page("Orchard", "The quince tree and the medlar tree stand here.\n")})
            asked = Asked(side, KIND)
            requests = first(9, COUNT, side.root, connection.store_path(side.root))
            assert len(requests) == COUNT
            told: Counter = Counter()
            for args in requests:
                refusal, _ = await asked.compare(args)
                told[refusal or "served"] += 1
            await unwritten(asked, requests[0], connection.store_path(side.root).parent)
            return told

    told = asyncio.run(scenario())
    assert set(told) <= {"served", "name_unresolved"} and told["served"] >= COUNT // 2, told
    print("== told", dict(told))
