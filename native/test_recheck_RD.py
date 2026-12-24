"""The door of the rare reads, as its recheck (part RD) found it: one test for each defect that is still there.

``PYTHONPATH=benchmarks:native:tests pytest -p conftest native/test_recheck_RD.py``. Stand-ins answer for the engine and
for the worker. In a real managed service, a file that was written all the time did the same as in the first test.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest
from test_read_door_on import on  # noqa: F401 - the fixture is used by name
from test_read_door_serve import OTHER, PAGE, ask  # noqa: F401 - the fixture is used by name
from test_read_door_shadow import mcp

from evermatter import (
    read_door,
    read_door_search,
    read_engine_review_state,
    read_engine_suggest_state,
)
from evermatter.read_door_process import DOOR

SHELF = "Knowledge Base/Shelf"


def listing(*names: str, size: int = 1) -> dict:
    """A folder of files that lie beside the store."""
    return {"path": SHELF, "truncated": False, "next_cursor": None, "entries": [
        {"name": name, "type": "file", "path": f"{SHELF}/{name}", "size_bytes": size, "updated": "2026-02-01",
         "frontmatter_type": None} for name in names]}


def overview(size: int) -> dict:
    return {"root": SHELF, "totals": {"files": 1, "dirs": 0, "bytes": size}, "tree": [], "oldest_unmodified": [],
            "largest": [{"path": "levels.csv", "bytes": size}], "junk": {"zero_byte": [], "sync_conflicts": []}}


#: What a folder holds at one moment after another, while no page is saved.
FOLDERS = {
    "a table that grows, in a list": lambda at: listing("levels.csv", size=at),
    "a table that grows, in an overview": overview,
    "pictures that keep coming": lambda at: listing(*(f"shot {number}.png" for number in range(at))),
}


@pytest.mark.parametrize("folder", FOLDERS.values(), ids=FOLDERS)
def test_a_folder_whose_files_change_all_the_time_keeps_its_command(on, monkeypatch, folder):  # noqa: F811
    """A device writes a line to a table many times a second, or a camera sends one picture after another, and a person
    looks at that folder. Both processes read it rightly, each at its own moment. The first such reply that is compared
    gives every folder listing back to the worker for the rest of the release, and the owner reads that a served reply was
    wrong. A table that is asked for by ``query_dataset`` is safe from this, because its reply names the bytes it was read
    from. A listing names nothing by which the two moments could be told apart."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))
    moments = itertools.count(1)

    def in_door(attempt):
        attempt.command = "browse_memory"
        return mcp(folder(next(moments)))

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, lambda: mcp(folder(next(moments)))
            assert await on.read(gets=folder(1)) == "served"
            await on.compared("browse_memory")
            assert len(on.in_door) == len(on.in_worker) == 2, "control: both were asked twice"

    asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == []


@pytest.fixture
def look(ask, monkeypatch):  # noqa: F811
    """Ask the door for a history or a note of a stand-in engine. Its state comes from the store, which there is none of."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_REVIEW_MEMORY", "on")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_COMPILE_SOURCE", "on")
    monkeypatch.setattr(read_engine_review_state, "review_frame_state", lambda: {})
    monkeypatch.setattr(read_engine_suggest_state, "suggest_frame_state", lambda _root: {})
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({}, []))
    return ask


def history(**named: object) -> dict:
    """How a page changed. ``named`` replaces the fields that name a page beside the versions."""
    timeline = {"chain_id": PAGE, "topic_anchor": PAGE, "span": {"from": "", "to": "", "n_versions": 1}, "versions": [
        {"path": PAGE, "title": "Oak", "status": "active", "date": "", "claims": {}, "transition": None}]}
    reply = {"target_path": PAGE, "timelines": [timeline], "truncation": []}
    for name, value in named.items():
        (timeline if name in timeline else reply)[name] = value
    return reply


@pytest.mark.parametrize("named", [
    {"target_path": OTHER}, {"chain_id": OTHER}, {"topic_anchor": OTHER},
], ids=lambda named: next(iter(named)))
def test_a_history_that_names_a_page_without_its_record_never_leaves(look, named):
    """A person asks how a page changed, and the reply names another page as the head of its chain, or as the page that the
    topic was found by. If the engine sends no record of that page, nobody decides whether its name may leave, and it
    leaves. The door looks for a missing record only behind the name ``path``, which none of these fields has. The engine
    of today does send each of these records, so only a later fault of it would show the name."""
    asked = {"mode": "evolution", "path": PAGE}
    assert look("review_memory", asked, history(), [{"path": PAGE}])[0] == "served", "control: each page has its record"
    assert look("review_memory", asked, history(**named), [{"path": PAGE}])[0] == "unrecorded"


def test_a_note_to_prepare_that_sends_its_reader_to_a_page_without_its_record_never_leaves(look):
    """A person has a note prepared, and the reply tells the agent to read another page in full. As above, that page has no
    record, nobody decides on its name, and the reply leaves."""
    def prepared(path: str) -> dict:
        name = PAGE.removesuffix(".md")
        return {
            "suggested_sources": [name], "suggested_connections": [], "source_excerpts": [{"path": name}], "warnings": [],
            "semantic_compilation": {"full_source_reads": [{"tool": "read_memory", "args": {"path": path}}]}}

    asked = {"sources": [PAGE]}
    assert look("compile_source", asked, prepared(PAGE), [{"path": PAGE}])[0] == "served", "control"
    assert look("compile_source", asked, prepared(OTHER), [{"path": PAGE}])[0] == "unrecorded"
