"""The door of the rare reads, as a blind review tried it (part RD): one test for each defect that it found, and one for
each condition of the door that could be taken out without any other test noticing.

``PYTHONPATH=benchmarks:native:tests pytest -p conftest native/test_review_RD.py``. Only the dataset test asks the real
engine: it builds one with cargo, or uses the binary that ``EVERMATTER_READ_ENGINE_BINARY`` names.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from types import SimpleNamespace

import pytest
from fastmcp import Client, FastMCP
from read_conformance import cases as conformance_cases
from read_conformance import engine as conformance_engine
from read_conformance.cli import PACKAGE, PUBLIC_CASES
from test_browse_listing_pages import _deny_unrelated_folder_to_owner
from test_dataset_parity import LAYOUTS, datasets  # noqa: F401 - the fixture is used by name
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_door_on import on  # noqa: F401 - the fixture is used by name
from test_read_door_serve import PAGE, ask  # noqa: F401 - the fixture is used by name
from test_read_door_shadow import mcp
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401

from evermatter import (
    commands,
    read_door,
    read_door_search,
    read_door_serve,
    read_door_shadow,
    read_engine_browse_state,
    read_engine_client,
    read_engine_connect_state,
    reply_judge,
)
from evermatter.collection_store import connection, runtime
from evermatter.governance import egress, policy, principal
from evermatter.read_door_process import DOOR

SHELF = "Knowledge Base/Shelf"
BROWSE = {"path": SHELF, "mode": "list"}


def folders(*names: str) -> dict:
    """A listing that holds these folders."""
    return {"path": SHELF, "entries": [{"name": name, "type": "directory", "path": f"{SHELF}/{name}"} for name in names],
            "truncated": False, "next_cursor": None}


@pytest.fixture
def listed(on, monkeypatch):  # noqa: F811
    """The ingress, the gate and a stand-in for the engine, with the folders on."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_BROWSE_MEMORY", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "browse_memory"}))
    return on


@pytest.fixture
def look(ask, monkeypatch):  # noqa: F811
    """Ask the door for a lookup of a stand-in engine. The parts of its state come from the store, which there is none of."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_BROWSE_MEMORY", "on")
    monkeypatch.setenv("EVERMATTER_READ_DOOR_CONNECT_MEMORY", "on")
    monkeypatch.setattr(read_engine_browse_state, "browse_frame_state", lambda _root: {})
    monkeypatch.setattr(read_engine_connect_state, "connect_frame_state", lambda _root: {})
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({}, []))
    return ask


# -- defects ------------------------------------------------------------------------------------------------------------


@LAYOUTS
def test_a_row_longer_than_the_header_has_the_same_key_from_both_processes(datasets):  # noqa: F811
    """A person asks for a table in which one line has a cell too many. The worker calls that cell ``None``. The engine
    calls it ``null``, the door sends that on, and the first sample of it takes every dataset away from the engine."""
    path = datasets.write("cuts.csv", "tool,width\nsaw,2,rusty\nplane,5\n")
    served = datasets.engine({"path": path})

    worker = FastMCP("worker")

    @worker.tool
    def asked() -> dict:
        return commands.op_query_dataset(datasets.root, path=path)

    async def by_the_worker():
        """The reply as the worker's own MCP library writes it."""
        async with Client(worker) as client:
            return (await client.call_tool_mcp("asked", {})).structuredContent

    rows = asyncio.run(by_the_worker())["rows"]
    assert rows[1] == {"tool": "plane", "width": "5"}, "control: the worker answered"
    if served.status == "served":  # to leave such a file to the worker is right as well
        assert json.loads(json.dumps(served.reply))["rows"] == rows


def test_a_hidden_folder_shown_twice_beside_saves_gives_the_command_back(listed, monkeypatch):
    """The engine lists a folder that the caller may not see, each time it is asked, while somebody saves pages. The count
    calls that a release that must not happen, and the next caller still gets the folder: for a page read the same two
    replies take the command from the door (``test_a_hidden_page_in_the_second_reply_withdraws_the_command...``)."""
    commits = itertools.count()
    monkeypatch.setattr(read_door_shadow, "moment", lambda _root: (("store", 0, next(commits)),))

    def in_door(attempt):
        attempt.command = "browse_memory"
        return mcp(folders("tools", "Hidden"))

    async def scenario():
        async with listed:
            listed.engine, listed.worker = in_door, lambda: mcp(folders("tools"))
            assert await listed.read(gets=folders("tools", "Hidden")) == "served"
            found = await listed.compared("browse_memory")
            assert reply_judge.GOVERNANCE in found["classes"]["differs"] and len(listed.in_door) == 2

    asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == ["browse_memory"]


def test_a_wrong_engine_under_several_callers_is_noticed(listed):
    """Four people read while the engine gives a wrong folder each time. Each reply goes out, the second look finds no free
    slot, and the status says every time that a file may have moved: no difference is counted and nothing is withdrawn."""
    def in_door(attempt):
        attempt.command = "browse_memory"
        if attempt.shadow:  # the second look, after the reply has left
            attempt.reason = "slots"
            return None
        return mcp(folders("tools", "Wrong"))

    async def scenario():
        async with listed:
            listed.engine, listed.worker = in_door, lambda: mcp(folders("tools"))
            for _ in range(6):
                if DOOR.status()["withdrawn"]:
                    break
                assert await listed.read(gets=folders("tools", "Wrong")) == "served"
                found = await listed.compared("browse_memory")
            return found

    found = asyncio.run(scenario())
    assert DOOR.status()["withdrawn"] or found["differs"]["count"], found["not_compared"]


def test_a_table_that_grows_between_all_the_reads_keeps_its_command(on, monkeypatch):  # noqa: F811
    """A device writes a line to a table many times a second. Both processes read it rightly, each at its own moment, and
    each says by ``sha256`` which bytes it read. All datasets go to the worker from then on, until the owner undoes it."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_QUERY_DATASET", "on")
    monkeypatch.setattr(DOOR, "routes", read_door.Routes({"read_page": "query_dataset"}))
    lines = itertools.count(1)

    def table(rows):
        return {"path": f"{SHELF}/levels.csv", "total_rows": rows, "provenance": {"sha256": f"{rows:064x}"}}

    def in_door(attempt):
        attempt.command = "query_dataset"
        return mcp(table(next(lines)))

    async def scenario():
        async with on:
            on.engine, on.worker = in_door, lambda: mcp(table(next(lines)))
            assert await on.read(gets=table(1)) == "served"
            await on.compared("query_dataset")

    asyncio.run(scenario())
    assert list(DOOR.status()["withdrawn"]) == []


@pytest.mark.parametrize(("worker", "door"), [
    ({"tree": [{"path": "", "frontmatter_pct": 100.0}]}, {"tree": [{"path": "", "frontmatter_pct": 100}]}),
    ({"provenance": {"row_indices": [0, 1]}}, {"provenance": {"row_indices": [False, True]}}),
    ({"provenance": {"row_indices": [0, 1]}}, {"provenance": {"row_indices": [0.0, 1.0]}}),
], ids=["a share", "two numbers as yes and no", "two places as fractions"])
def test_replies_with_other_bytes_are_not_counted_as_the_same(worker, door):
    """A caller reads ``100`` or ``[false, true]`` where the worker says ``100.0`` or ``[0, 1]``, and the status counts the
    two replies as the same: Python calls such values equal, and a client that shows or stores them does not."""
    assert json.dumps(worker) != json.dumps(door)
    assert read_door_shadow.compare(mcp(worker), mcp(worker), ([], [])).verdict == "same", "control"
    assert read_door_shadow.compare(mcp(worker), mcp(door), ([], [])).verdict == "differs"


def test_the_status_can_name_what_an_entity_and_an_address_say():
    """The owner reads in the status that a lookup differs in ``$.reply.*``, and cannot learn that it is the type of an
    entity, or how many candidates were left out. ``native/test_read_door_lookups.py`` finds the same in a service."""
    said = ("entity_type", "entity_family", "omitted_candidate_count", "category", "max_comments")
    assert [field for field in said if reply_judge.name(field) == "*"] == []


def test_the_scoreboard_compares_a_lookup_whose_record_is_not_whole(monkeypatch):
    """Whoever runs the scoreboard gets a ``KeyError`` at the first folder, link or address and no table at all: the engine
    leaves ``whole`` out of a record where it is false."""
    records = [{"path": "Shelf/oak.md", "unit": "Shelf/oak.md", "revision": 1, "fragment": ""},
               {"path": "Shelf/elm.md", "unit": "Shelf/elm.md", "revision": 1, "fragment": "elm.md"},
               {"path": "Shelf/saw.csv", "unit": "Shelf/saw.csv", "revision": 1, "fragment": "", "whole": True}]

    async def called(_client, _op, _call):
        return read_engine_client.EngineReply("served", None, {}, records=records), {}

    monkeypatch.setattr(conformance_engine, "_called", called)
    asked = SimpleNamespace(_client=None)
    answer = asyncio.run(conformance_engine.Engine.ask(asked, "browse", {}, None))
    assert [record["path"] for record in answer.records] == ["Shelf/elm.md", "Shelf/saw.csv"]


def test_the_scoreboard_asks_for_folders_that_the_worker_finds():
    """The scoreboard says that it compares a folder of notes and its first page. The worker takes no folder with a slash
    at its end, so both sides say that there is no such folder, and the baseline would take that for a refusal."""
    listings = {case.id: case.args["arguments"]["path"] for case in conformance_cases.load(PUBLIC_CASES)
                if case.op == "browse" and case.args["operation"] == "files.folders"}
    assert listings and [name for name, path in listings.items() if path.endswith("/")] == []


def test_the_baseline_of_the_scoreboard_names_each_lookup():
    """A lookup that matches today and is refused tomorrow passes: the baseline names none of them, neither among those that
    must match nor with the reason why it is not compared."""
    baseline = json.loads((PACKAGE / "baseline.json").read_text(encoding="utf-8"))
    named = {*baseline["must_match"], *baseline["not_compared"]}
    lookups = [case.id for case in conformance_cases.load(PUBLIC_CASES) if case.op in ("browse", "dataset", "connect", "address")]
    assert lookups and [case for case in lookups if case not in named] == []


# -- conditions that no test noticed when they were taken out -----------------------------------------------------------


def test_an_overview_that_names_a_conflicting_copy_without_its_record_never_leaves(look):
    """A caller reads the name of a conflicting copy that nobody decided: only ``zero_byte`` of the two lists was tried."""
    def left(copy):
        reply = {"root": SHELF, "tree": [], "largest": [], "oldest_unmodified": [],
                 "junk": {"zero_byte": [], "sync_conflicts": copy}}
        return look("browse_memory", {"path": SHELF}, reply)[0]

    assert (left([]), left(["oak (copy).md"])) == ("served", "unrecorded")


def test_the_engine_is_told_of_the_files_that_a_connection_reads_beside_the_store(look, vault, monkeypatch):
    """A caller gets links from a file beside the store that was replaced meanwhile, since nobody named it to the engine."""
    beside = connection.store_path(vault).parent / "beside.sqlite"
    beside.parent.mkdir(parents=True, exist_ok=True)
    beside.write_bytes(b"rows")
    monkeypatch.setattr(read_door_search, "frame_state", lambda _root: ({"of": "search"}, [beside.name]))
    look("connect_memory", {"operation": "resolve-entity", "name": "Oak"}, {"candidates": []})
    assert beside.name in look.frames[-1]["store"]["files"]


def test_a_listing_read_before_a_connector_was_closed_never_leaves(look, monkeypatch):
    """A caller gets a listing that was read before the owner changed what the connectors may show."""
    def closed():
        monkeypatch.setattr(read_engine_client, "boundary_digest", lambda _root: "another")

    assert look("browse_memory", BROWSE, folders(), meanwhile=closed)[0] == "configuration_moved"


def test_a_rule_counts_although_the_request_keeps_the_rules_it_began_with(look, vault):
    """A caller gets a listing after a rule that forbids it: the request decides by the rules of its beginning, and the
    release has to look at those of now."""
    def ruled():
        _deny_unrelated_folder_to_owner(vault)

    with policy.request_policy_snapshot():
        policy.load(vault)
        assert look("browse_memory", BROWSE, folders(), meanwhile=ruled)[0] == "governance_moved"


def test_a_caller_who_is_not_the_owner_is_counted_as_that_before_the_engine_works(look, vault):
    """Somebody else's lookup reaches the engine, or is counted among the owner's reads."""
    ready = {command.name: command for command in commands.product_commands_for("mcp")}
    attempt = read_door.Attempt(started=time.monotonic() + 60)
    token = read_door.ATTEMPT.set(attempt)
    try:
        with principal.request_scope(principal.RequestPrincipal(audience_id="external", surface="mcp")):
            with pytest.raises(read_door_serve.Pass) as passed:
                read_door_serve.dispatch(ready["browse_memory"], vault, **BROWSE)
    finally:
        read_door.ATTEMPT.reset(token)
    assert (passed.value.reason, attempt.owners, look.frames) == ("not_owner", False, [])


def test_a_write_of_a_command_that_is_on_never_reaches_the_engine(look):
    """A person saves a record, and the door asks the engine for it as if it were a read."""
    reason, _, _ = look("record_memory", {"action": "retract", "collection": PAGE}, {})
    assert (reason, look.frames) == (read_door.NOT_A_READ, [])


def test_a_listing_that_comes_after_its_time_never_leaves(look):
    """A caller whose time is over gets the engine's reply and a receipt, while the ingress already asks the worker."""
    def late():
        look.attempts[-1].started -= 1000

    reason, _, receipts = look("browse_memory", BROWSE, folders(), meanwhile=late)
    assert (reason, receipts) == ("budget", [])


def test_no_operation_of_the_public_read_tool_is_a_lookup_by_its_rest_path_alone(monkeypatch):
    """The owner's status counts every REST call of the public read tool as a listing, whatever it asked for: that tool
    has many operations, and its path names none."""
    monkeypatch.setenv("EVERMATTER_READ_DOOR_BROWSE_MEMORY", "shadow")
    routes = read_door_serve.shadowed()

    def asked(path):
        return routes.command({"type": "http", "method": "POST", "path": path, "headers": []}, b"{}")

    assert (asked("/api/browse_memory"), asked("/api/inspect_memory")) == ("browse_memory", None)


def test_a_refusal_of_the_engine_is_worded_by_the_worker(look):
    """A caller gets an error that the engine made up, instead of the worker's own words with what to change."""
    assert look("connect_memory", {"operation": "resolve-entity", "name": "Oak"},
                {"error": {"code": "NOT_FOUND", "message": "No."}})[0] == "refused"


def test_a_lookup_that_names_a_page_of_the_store_is_decided_beside_the_store(look, monkeypatch):
    """No link to a page of a collection ever comes from the engine: without the store at hand, the release takes each page
    that the store owns for one that is withheld."""
    beside = []
    decide = egress.release_among

    def noted(root, paths, **how):
        beside.append(runtime.READER_BESIDE.get() is not None)
        return decide(root, paths, **how)

    monkeypatch.setattr(egress, "release_among", noted)
    assert look("browse_memory", BROWSE, folders(), [{"path": PAGE}])[0] == "served"
    assert beside and all(beside)


def test_what_only_the_door_kept_back_counts_beside_another_difference_of_a_lookup():
    """The engine names a page that must not leave and has a wrong count as well. The status calls both a file that came
    between two reads, although the page was kept back by a rule and not by a save."""
    kept_back = {read_door.mark({"kind": read_door.WITHHELD, "path": PAGE}): "withheld $.records[]"}
    found = read_door_shadow.compare(mcp({"count": 1}), mcp({"count": 2}), ([], []), kept_back, lookup=True)
    assert found.verdict == "differs" and reply_judge.GOVERNANCE in found.classes


def test_what_an_earlier_request_learned_of_the_rules_decides_no_later_one(look, vault):
    """A caller gets what a rule forbids by now, because the door still holds the rules of the request before: the worker
    clears them with each change, and nothing tells the door."""
    forgotten = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(egress, "clear_decision_memo", lambda: forgotten.append("decisions"))
        assert look("browse_memory", BROWSE, folders())[0] == "served"
    assert forgotten, "each request asks again"


def test_a_door_that_was_silent_is_not_asked_again_before_it_answers_its_manager(on, monkeypatch):  # noqa: F811
    """Each caller waits the whole limit for a door that hangs, instead of only the first one until the next probe."""
    monkeypatch.setattr(read_door, "BUDGET_MS", 40)
    monkeypatch.setattr(read_door, "SILENCE_MS", 10)

    async def never(_attempt):
        await asyncio.Event().wait()

    async def scenario():
        async with on:
            on.engine = never
            assert await on.read() == "door_silent"
            assert on.door.routes is None

    asyncio.run(scenario())


def test_a_first_difference_of_a_lookup_beside_a_save_is_put_down_to_the_save():
    """The status tells the owner that a file outside the store moved, where a save lay between the two reads."""
    found = read_door_shadow.compare(mcp({"count": 1}), mcp({"count": 2}), ([], []), lookup=True)
    settled = [read_door_shadow.settled(found, moved=moved, marked=True, again=False).verdict for moved in (False, True)]
    assert settled == [read_door_shadow.FILES_MOVED, read_door_shadow.STORE_MOVED]


def test_the_surface_words_a_lookup_of_the_door_and_no_other_reply_of_it(monkeypatch):
    """A caller of a lookup gets the internal names of calls, or a page of the engine is worded a second time."""
    monkeypatch.setattr(read_door, "_dispatcher", lambda *_: None)
    assert {command for command in read_door.COMMANDS if read_door.words_reply(command, {"action": "query"})} == {
        *read_door.LOOKUPS, "plan_memory"}
