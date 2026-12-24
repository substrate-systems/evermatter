"""What the read door adds for a lookup (design D10): which public calls it takes, what the engine is told, the release of
a reply that also says things of no single page, and what the shadow makes of two lookups that differ.

The engine is the stand-in of ``test_read_door_serve``. ``native/test_read_door_lookups.py`` asks the real one.
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_read_door_on import on  # noqa: F401 - the fixture is used by name
from test_read_door_search import QUERY, logged
from test_read_door_serve import OTHER, PAGE, ask  # noqa: F401 - the fixture is used by name
from test_read_door_shadow import halves, mcp, shadow  # noqa: F401 - the fixtures are used by name

from evermatter import (
    read_door,
    read_door_search,
    read_door_serve,
    read_door_shadow,
    read_engine_address_state,
    read_engine_browse_state,
    read_engine_connect_state,
    read_engine_dataset_state,
    read_engine_search_state,
    reply_judge,
)
from evermatter.collection_store import connection
from evermatter.governance import egress
from evermatter.read_door_process import DOOR

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

SHELF = "Knowledge Base/Shelf"
TABLE = "Knowledge Base/Shelf/tools.csv"
SWITCH = "EVERMATTER_READ_DOOR_"


@pytest.fixture
def look(ask, vault, monkeypatch):  # noqa: F811
    """Ask the door for a lookup. The parts of its state come from the store, which this vault has none of."""
    for file, text in ((f"{SHELF}/oak.md", "# Oak\n"), (f"{SHELF}/tools/saw.md", "# Saw\n"), (TABLE, "tool\nsaw\n")):
        (vault / file).parent.mkdir(parents=True, exist_ok=True)
        (vault / file).write_text(text, encoding="utf-8")
    for command in read_door.LOOKUPS:
        monkeypatch.setenv(SWITCH + command.upper(), "on")
    monkeypatch.setattr(read_engine_browse_state, "browse_frame_state", lambda _root: {"of": "browse"})
    monkeypatch.setattr(read_engine_dataset_state, "dataset_frame_state", lambda _root: {"of": "dataset"})
    monkeypatch.setattr(read_engine_connect_state, "connect_frame_state", lambda _root: {"of": "connect"})
    monkeypatch.setattr(read_engine_address_state, "address_frame_state", lambda _root: {"of": "address"})
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({"of": "search"}, []))
    return ask


def listing(*entries: tuple[str, str]) -> dict:
    return {"path": SHELF, "entries": [{"name": path.rpartition("/")[2], "type": kind, "path": path} for path, kind in entries],
            "truncated": False, "next_cursor": None}


def overview(**more) -> dict:
    return {
        "scope_note": "Every file.", "root": SHELF, "totals": {"files": 2, "dirs": 1}, "kb": {"present": True, "path": SHELF},
        "tree": [{"path": "", "depth": 0, "sample_names": ["oak.md"]}, {"path": "tools", "depth": 1, "sample_names": ["saw.md"]}],
        "junk": {"zero_byte": [], "sync_conflicts": [], "counts": {"zero_byte": 0}}, "largest": [], "oldest_unmodified": [],
        "skipped": {"dirs": ["tools/.cache"], "oversized_files": 0}, "warnings": [], **more}


def below(*names: str) -> list[dict]:
    """The records of an overview: each file by its place below the folder."""
    return [{"path": f"{SHELF}/{name}", "fragment": json.dumps(name)} for name in names]


BROWSE, OVERVIEW = {"path": SHELF, "mode": "list"}, {"path": SHELF}
INBOUND = {"operation": "inbound-links", "target": "Oak"}
ENTITY = {"operation": "resolve-entity", "name": "Oak"}
URL = {"url": "https://example.test/oak"}


def test_the_public_read_tool_brings_a_lookup_by_its_operation(monkeypatch):
    """Catches a lookup that no public call reaches, a door that takes every operation of the public read tool for one, and
    an operation that the engine does not answer and that the shadow forgets."""
    for command in read_door.COMMANDS:
        monkeypatch.setenv(SWITCH + command.upper(), "shadow")
    routes = read_door_serve.shadowed()

    def asked(operation, tool="inspect_memory", path="/mcp"):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": tool, "arguments": operation if operation is None else {"operation": operation, "arguments": {}}}})
        return routes.command({"type": "http", "method": "POST", "path": path, "headers": []}, body.encode())

    assert {operation: asked(operation) for operation in (
        "files.folders", "files.overview", "dataset.query", "connections.inbound_links", "connections.resolve_entity",
        "connections.resolve_relation", "connections.suggest_links", "sources.by_url",
    )} == {
        "files.folders": "browse_memory", "files.overview": "browse_memory", "dataset.query": "query_dataset",
        "connections.inbound_links": "connect_memory", "connections.resolve_entity": "connect_memory",
        "connections.resolve_relation": "connect_memory", "connections.suggest_links": "connect_memory",
        "sources.by_url": "inspect_source_url"}
    assert asked("files.list") is asked("plans.status") is asked("files") is asked(7) is asked(None) is None
    assert asked("files.folders", tool="read_page") == "read_memory", "a tool of one command needs no operation"
    assert asked("files.folders", path="/api/browse_memory") == "browse_memory"
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "off")
    assert "browse_memory" not in {**read_door_serve.shadowed().tools}.values()


@pytest.mark.parametrize(("command", "arguments", "reply", "parts"), [
    ("browse_memory", BROWSE, listing((PAGE, "file")), {"browse"}),
    ("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": []}, {"dataset"}),
    ("connect_memory", INBOUND, {"target": PAGE, "inbound": [], "count": 0}, {"search", "connect"}),
    ("inspect_source_url", URL, {"state": "none", "sources": [], "count": 0}, {"address"}),
])
def test_the_engine_gets_the_commands_own_arguments_and_the_state_of_its_operation(look, command, arguments, reply, parts):
    """Catches a lookup that goes to the engine as the public tool spells it, or without the part that it is decided by."""
    records = [{"path": path, "whole": command == "query_dataset"} for path in (PAGE, TABLE)]
    assert look(command, arguments, reply, records)[0] == "served"
    frame = look.frames[-1]
    assert frame["args"] == arguments
    assert {name: part["of"] for name, part in frame["state"].items() if name != "read"} == {part: part for part in parts}
    assert "surface" in frame["state"]["read"]


def test_what_a_lookup_cannot_be_served_for_is_known_before_the_engine_works(look, monkeypatch):
    """Catches a suggestion of links that waits for the engine's refusal, and a vault that moved while its state was read
    or whose store is away, which ends as a fault of the door."""
    assert look("connect_memory", {"operation": "suggest-links", "path": PAGE}, {})[0] == "args_unported"
    assert look("connect_memory", {"operation": "graph-context", "path": PAGE}, {})[0] == "args_unported"
    assert look.frames == []

    def fails(error):
        def state(_root):
            raise error
        return state

    monkeypatch.setattr(read_engine_connect_state, "connect_frame_state", fails(read_engine_search_state.OverlayMoved()))
    assert look("connect_memory", ENTITY, {})[0] == "vocabulary_moved"
    monkeypatch.setattr(read_engine_address_state, "address_frame_state", fails(connection.CollectionStoreError("STORE_AWAY", "no store")))
    assert look("inspect_source_url", URL, {})[0] == "store_closed"
    assert look.frames == []


@pytest.mark.parametrize(("command", "arguments", "reply", "records"), [
    ("browse_memory", BROWSE, listing((f"{SHELF}/tools", "directory")), []),
    ("browse_memory", BROWSE, {**listing(), "diagnostics": {"skipped_entries": [{"name": "a", "path": f"{SHELF}/a", "code": "GONE"}]}}, []),
    ("browse_memory", OVERVIEW, overview(), below("oak.md", "tools/saw.md")),
    ("connect_memory", INBOUND, {"target": PAGE, "inbound": [], "count": 0}, []),
    ("connect_memory", {"operation": "resolve-relation", "query": "holds"},
     {"candidates": [{"key": "part_of"}], "context": {"path": PAGE, "target": "Oak"}}, []),
    ("inspect_source_url", URL, {"state": "none", "url": URL["url"], "sources": [], "count": 0}, []),
], ids=["a folder", "a file that no process could open", "an overview", "no link", "no page", "no Source"])
def test_what_is_of_no_single_page_leaves_while_the_governance_stands(look, vault, command, arguments, reply, records):
    """Catches a folder, a count or "there is none" that the door hands back because no record stands for it, and one that
    it lets go under a policy which changed after the frame was built."""
    way, served, _ = look(command, arguments, reply, records)
    assert (way, served) == ("served", reply)
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert look(command, arguments, reply, records, meanwhile=deny)[::2] == ("governance_moved", [])


@pytest.mark.parametrize(("command", "arguments", "reply", "intents"), [
    ("read_memory", {"path": OTHER}, {"path": OTHER, "body": "# Deploy", "cited_by": {"state": "ready", "items": [], "count": 7}}, ()),
    ("ask_memory", QUERY, {"user_summary": "Found 1 match.", "hits": [{"path": OTHER, "title": "Deploy"}]}, (logged([OTHER]),)),
    ("connect_memory", {"operation": "inbound-links", "target": "Deploy"}, {"target": OTHER, "inbound": [], "count": 0}, ()),
    ("browse_memory", {"path": SHELF, "mode": "list"}, {**listing((OTHER, "file")), "truncated": True, "next_cursor": "1"}, ()),
], ids=["a count beside the listed rows", "a place in a ranking", "another page of the name", "a file after the cut"])
def test_a_page_that_only_decided_a_reply_holds_it_back_once_it_is_withheld(
        look, vault, monkeypatch, command, arguments, reply, intents):
    """Catches a reply that a page decided which it does not show. No record names that page. The page that the reply shows
    may still leave under the new policy, so only the comparison of the governance can hold the reply back."""
    monkeypatch.setenv(SWITCH + command.upper(), "on")
    asked = command, arguments, reply, [{"path": OTHER}]
    assert look(*asked, intents=intents)[0] == "served"
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    assert look(*asked, intents=intents, meanwhile=deny)[::2] == ("governance_moved", [])
    assert look(*asked, intents=intents)[0] == "served", "control: the page that it shows is not withheld"


@pytest.mark.parametrize(("command", "arguments", "reply", "records"), [
    ("browse_memory", BROWSE, listing((f"{SHELF}/tools", "directory"), (PAGE, "file")), [{"path": OTHER}]),
    ("browse_memory", OVERVIEW, overview(), below("oak.md")),
    ("browse_memory", OVERVIEW, overview(), below("oak.md", "saw.md")),
    ("browse_memory", OVERVIEW, overview(largest=[{"path": "tools/elm.pdf", "bytes": 9}]), below("oak.md", "tools/saw.md")),
    ("browse_memory", OVERVIEW, overview(oldest_unmodified=[{"path": "yew.md"}]), below("oak.md", "tools/saw.md")),
    ("browse_memory", OVERVIEW, overview(junk={"zero_byte": ["ash.md"], "sync_conflicts": []}), below("oak.md", "tools/saw.md")),
    ("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": [{"path": "a"}]}, [{"path": "a"}]),
    ("connect_memory", INBOUND, {"target": PAGE, "inbound": [{"path": OTHER}], "count": 1}, [{"path": PAGE}]),
    ("connect_memory", INBOUND, {"inbound": [], "derived_mentions": {"mentions": [{"path": OTHER}]}}, []),
    ("connect_memory", ENTITY, {"status": "candidate", "candidates": [{"path": OTHER}]}, []),
    ("connect_memory", {"operation": "resolve-relation", "query": "holds"},
     {"unregistered_pressure": [{"count": 1, "examples": [{"path": OTHER, "anchor": None}]}]}, []),
    ("inspect_source_url", URL, {"state": "found", "sources": [{"path": OTHER}], "count": 1}, []),
    ("inspect_source_url", URL, {"state": "found", "sources": [], "same_bytes": {"path": OTHER}}, []),
], ids=["a file", "a sample", "a sample of another folder", "the largest", "the oldest", "an empty file", "a dataset", "a link",
        "a mention", "an entity", "an example", "a Source", "the same bytes"])
def test_a_file_that_no_record_names_never_leaves(look, command, arguments, reply, records):
    """Catches a name that the engine shows and that nobody decided the release of."""
    assert look(command, arguments, reply, records)[::2] == ("unrecorded", [])


def test_a_page_withheld_while_the_engine_looked_does_not_leave(look, vault):
    """Catches a listing whose files are decided by the state that the engine was sent."""
    deny = lambda: _deny_unrelated_folder_to_owner(vault)  # noqa: E731
    shown = "browse_memory", BROWSE, listing((PAGE, "file")), [{"path": PAGE}]
    assert look(*shown)[0] == "served"
    assert look(*shown, meanwhile=deny)[::2] == ("withheld", [])


def test_the_whole_text_of_a_dataset_is_decided_and_a_list_is_not(look, monkeypatch):
    """Catches a dataset whose rows leave although the caller may only know that the file is there."""
    decided, among = [], egress.release_among

    def noted(root, paths, *, level, **how):
        paths = list(paths)
        decided.extend((path, level) for path in paths)
        return among(root, paths, level=level, **how)

    monkeypatch.setattr(egress, "release_among", noted)
    assert look("query_dataset", {"path": TABLE}, {"path": TABLE, "rows": []}, [{"path": TABLE, "whole": True}])[0] == "served"
    assert set(decided) == {(TABLE, egress.LEVEL_FULL)}
    decided.clear()
    assert look("browse_memory", BROWSE, listing((TABLE, "file")), [{"path": TABLE, "whole": False}])[0] == "served"
    assert set(decided) == {(TABLE, egress.RELEASE_FLOOR)}


# -- the shadow --------------------------------------------------------------------------------------------------------


COUNTED = overview()
RECOUNTED = overview(totals={"files": 3, "dirs": 1})
#: A folder that only the engine names.
FOUND = overview(tree=[*COUNTED["tree"], {"path": "hidden", "depth": 1, "sample_names": []}])


@pytest.fixture
def looked(halves, monkeypatch):  # noqa: F811
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "shadow")
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: ())
    monkeypatch.setattr(DOOR, "shadowed", read_door.Routes({"read_page": "browse_memory"}))
    halves.upstream.advertise(None, DOOR.shadowed)
    return halves


@pytest.mark.parametrize(("door", "again", "counts", "blocks"), [
    ([RECOUNTED, COUNTED], (200, mcp(COUNTED)), {"same": 1}, None),
    ([RECOUNTED, RECOUNTED], (200, mcp(RECOUNTED)), {"same": 1}, None),
    ([RECOUNTED, RECOUNTED], (200, mcp(COUNTED)), {"differs": 1}, "$.reply.totals.files:value"),
    ([FOUND, FOUND], (200, mcp(COUNTED)), {"differs": 1}, "governance"),
    ([FOUND, COUNTED], (200, mcp(COUNTED)), {"same": 1}, None),
    ([RECOUNTED, None], (200, mcp(COUNTED)), {read_door_shadow.FILES_MOVED: 1}, None),
    ([FOUND, FOUND], (500, b""), {read_door_shadow.FILES_MOVED: 1}, None),
], ids=["a file that came", "a file that the worker sees next", "a wrong count", "a folder that only the engine names",
        "a folder that went", "no door the second time", "no worker the second time"])
def test_the_first_difference_of_a_lookup_is_read_once_more(looked, door, again, counts, blocks):
    """Catches a picture saved between two reads that counts as a fault of the engine or as a page that it gives away, and a
    count or a folder name that is wrong each time and passes as equal, or without a word."""
    def answer(attempt):
        attempt.command = "browse_memory"
        reply = door[len(looked.asked) - 1]
        return None if reply is None else mcp(reply)

    looked.answer, looked.again = answer, again
    asyncio.run(looked.read(mcp(COUNTED)))
    found = looked.counted("browse_memory")
    assert found["reads"] == 1 and len(looked.asked) == 2
    assert {name: found[name]["count"] for name in ("same", "differs") if found[name]["count"]} | found["not_compared"] == counts
    named = [reason for reason in found["blocks_a_switch"] if not reason.startswith("not known yet")]
    assert blocks in named if blocks else named == [], found
    if blocks != "governance":
        assert "governance" not in named


def test_what_only_the_door_kept_back_of_a_lookup_counts_at_once(looked):
    """Catches a release that the worker made and the door refused, and that waits for a second look."""
    def kept_back(attempt):
        attempt.command, attempt.reason = "browse_memory", "withheld"
        attempt.kept_back = {read_door.mark({"kind": "withheld", "path": PAGE}): "withheld $.records[]"}

    looked.answer = kept_back
    asyncio.run(looked.read(mcp(COUNTED)))
    found = looked.counted("browse_memory")
    assert found["only_the_door_kept_back"] == 1 and found["blocks_a_switch"][0] == "governance" and len(looked.asked) == 1


@pytest.mark.parametrize(("second", "withdrawn"), [(COUNTED, []), (RECOUNTED, ["browse_memory"])], ids=["once", "twice"])
def test_a_served_lookup_that_differs_is_given_back_only_when_it_differs_again(on, monkeypatch, second, withdrawn):  # noqa: F811
    """Catches a command that goes back to the worker for a file that came between two reads, and a wrong count that is
    served on."""
    monkeypatch.setenv(SWITCH + "BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))

    def engine(attempt):
        attempt.command = "browse_memory"
        return mcp(RECOUNTED if len(on.in_door) < 2 else second)

    async def scenario():
        async with on:
            on.engine = engine
            on.worker = lambda: mcp(COUNTED)
            assert await on.read(gets=RECOUNTED) == "served"
            return await on.compared("browse_memory")

    found = asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == withdrawn and len(on.in_door) == 2
    assert (found["same"]["count"], found["differs"]["count"]) == ((0, 1) if withdrawn else (1, 0)), found


def test_the_names_of_a_lookups_fields_are_known_and_the_owners_are_not():
    """Catches a difference in a lookup that the status can only show as an unknown field."""
    def keys(part):
        if isinstance(part, dict):
            for key, value in part.items():
                yield key
                yield from keys(value)
        elif isinstance(part, list):
            for value in part:
                yield from keys(value)

    assert [key for key in keys([overview(), listing((PAGE, "file"))]) if reply_judge.name(key) == "*"] == []
    assert reply_judge.name("blade_width") == "*"
