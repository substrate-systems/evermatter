"""A caller keeps the graph's part of a reply while the graph trails only by a write that is withheld from that caller.

The graph follows a write later than the page. Here nothing brings it forward after the write, so it trails by the
withheld page alone.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_deleted_pages_leave_recall import (  # noqa: F401 - fixtures
    KB,
    MILL,
    OWNER,
    PERSON,
    PRODUCT,
    TALK,
    WHEEL_TALK,
    Served,
    _apart,
    _freeze,
    _page,
    _recall,
    _text,
    _watched,
    coordinator_url,
    served,
    stored,
    vault,
)
from test_dimension_display import _seed_live_recall, _vault, _write
from test_governance_egress import _external, _reset_caches
from test_working_set_withheld_twins import _withhold

from evermatter import (
    commands,
    epistemic_graph,
    find,
    freshness,
    graph_sync,
    review_context,
    working_set,
)
from evermatter.governance import egress, principal

pytestmark = pytest.mark.timeout(300)  # a vault with a store starts slowly on a busy machine

#: The withheld pages: one that links to the visible mill, the place of a new one, and where the first one moves.
QUARRY, NEW, MOVED = f"{KB}/Notes/slate-quarry.md", f"{KB}/Notes/gravel-pit.md", f"{KB}/Notes/old-slate-quarry.md"
QUARRY_PAGE = _page("Slate Quarry", "Cuts slate for the roof", TALK, 20, "It pays the [[tidewater-mill]].")
NEW_PAGE = _page("Gravel Pit", "Sieves the gravel", TALK, 21, "It pays the [[tidewater-mill]] too.")
WITHHELD_WORDS = ("slate-quarry", "Slate Quarry", "Cuts slate", "Cuts nothing", "gravel-pit", "Gravel Pit")
TURN = "What is new at the Tidewater Mill?"
WRITES = ("edit", "new")
WAYS = (*WRITES, "delete", "move")


def _change_files(root: Path, way: str) -> None:
    """One change of a withheld page as the service publishes it; the graph is not told (see `_write_as_the_service_does`)."""
    quarry, changed, deleted = root / QUARRY, [], []
    if way == "edit":
        quarry.write_text(quarry.read_text(encoding="utf-8").replace("Cuts slate", "Cuts nothing"), encoding="utf-8")
        changed = [quarry]
    elif way == "new":
        (root / NEW).write_text(_text(NEW_PAGE), encoding="utf-8")
        changed = [root / NEW]
    elif way == "delete":
        quarry.unlink()
        deleted = [quarry]
    else:
        quarry.rename(root / MOVED)
        changed, deleted = [root / MOVED], [quarry]
    freshness.on_files_changed(root, changed=changed, deleted=deleted)
    find.on_resolver_files_changed(
        root, [page.relative_to(root).as_posix() for page in changed], [page.relative_to(root).as_posix() for page in deleted],
    )


def _change_store(served: Served, way: str) -> None:  # noqa: F811 - the parameter is that fixture's value
    """The same changes by command: a store's graph rows are written with the page."""
    if way == "edit":
        served.run("edit_memory", path=QUARRY, why="It closed.", operation={
            "kind": "patch_frontmatter", "field": "summary", "value": "Cuts nothing now",
        })
    elif way == "new":
        fields, body = NEW_PAGE
        served.run("manage_memory_file", operation="create", path=NEW, content=body, frontmatter=fields)
    elif way == "delete":
        served.run("manage_memory_file", operation="delete", path=QUARRY, confirm=True, force_orphan=True)
    else:
        served.run("manage_memory_file", operation="move", old_path=QUARRY, new_path=MOVED)


def _current(root: Path) -> None:
    """Bring the graph to the vault, so that only the change under test can make it trail."""
    graph_sync.await_active_rebuild(root)
    index = epistemic_graph.EpistemicGraphIndex(root)
    if not index.available():
        index.rebuild_all()
    assert index.available()


def _trails(root: Path, way: str) -> None:
    """Control: the graph refuses a reader without a view, and the registry knows what changed since."""
    assert not epistemic_graph.EpistemicGraphIndex(root).available()
    assert freshness.live_recall_checkpoint(root, "vault") is not None, way


def _recalls(root: Path, caller, monkeypatch) -> dict[str, dict]:
    """The whole reply of a recall without and with a map, without the token and the id that are new in each reply."""
    said = {}
    for mode in ("anchors", "maps"):
        monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", mode)
        said[mode] = _recall(root, TURN, caller)
        for own in ("continuity", "served_context_id"):
            said[mode].pop(own, None)
    return said


def _pointers(said: Mapping) -> list[str]:
    return [pointer["title"] for pointer in said["anchors"]["pointers"] if pointer["role"] == "connections"]


def _settled(served: Served, monkeypatch, *withheld: str) -> None:  # noqa: F811 - the parameter is that fixture's value
    """A served vault with the withheld page, its index and its graph current, and no background pass from here on.

    `withheld` names the places of further pages that its reader may not see.
    """
    root = served.root
    if served.writer is None:
        _write(root, QUARRY, _text(QUARRY_PAGE))
    else:
        fields, body = QUARRY_PAGE
        served.run("manage_memory_file", operation="create", path=QUARRY, content=body, frontmatter=fields)
    _withhold(root, QUARRY, NEW, MOVED, *withheld, ceiling=0)
    _reset_caches()  # this empties the registry of changes too, so the watcher starts after it
    if served.writer is None:
        _watched(root)
    served.warm()
    _current(root)
    _freeze(monkeypatch)


@pytest.mark.parametrize("way", WRITES)
@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_a_recall_keeps_its_connections_while_the_graph_trails_a_withheld_page(served, monkeypatch, way):  # noqa: F811
    _settled(served, monkeypatch)
    caller = _external()
    before = _recalls(served.root, caller, monkeypatch)
    assert _pointers(before) == ["Copper wheel ordered"], "control: the reply holds the pointer of the connections part"
    assert _recalls(served.root, caller, monkeypatch) == before, "control: the same question has the same reply"

    _change_files(served.root, way)

    _trails(served.root, way)
    after = _recalls(served.root, caller, monkeypatch)
    assert not (apart := _apart(before, after)), apart
    assert not [word for word in WITHHELD_WORDS if word in str(after)]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("served", ["store"], indirect=True)
def test_a_recall_from_a_store_keeps_its_connections_when_a_withheld_page_changes(served, monkeypatch, way):  # noqa: F811
    _settled(served, monkeypatch)
    caller = _external()
    before = _recalls(served.root, caller, monkeypatch)
    assert _pointers(before) == ["Copper wheel ordered"], "control"

    _change_store(served, way)

    after = _recalls(served.root, caller, monkeypatch)
    assert _pointers(after) == _pointers(before)
    assert not [word for word in WITHHELD_WORDS if word in str(after)]


@pytest.mark.parametrize("served", ["files"], indirect=True)
def test_the_owners_recall_opens_the_graph_as_before(served, monkeypatch):  # noqa: F811
    """The owner sees the changed page, so the owner's reply may change, and no filter is built or asked for it."""
    _settled(served, monkeypatch)
    before = _recalls(served.root, OWNER, monkeypatch)
    assert sorted(_pointers(before)) == ["Copper wheel ordered", "Slate Quarry"], "control: the owner sees the other neighbour"
    readers = []
    opened = epistemic_graph.EpistemicGraphIndex._open_read_snapshot

    def spy(index, **how):
        readers.append(how.get("reader"))
        return opened(index, **how)

    monkeypatch.setattr(epistemic_graph.EpistemicGraphIndex, "_open_read_snapshot", spy)
    _change_files(served.root, "edit")

    assert _pointers(_recalls(served.root, OWNER, monkeypatch)) == []
    assert readers and set(readers) == {None}


# The other readers of the same graph -------------------------------------------------------------------------------- #

SEASON, FRIEND = f"{KB}/Notes/coastal-season.md", f"{KB}/Entities/People/aria-vale.md"


def _library(tmp_path: Path) -> Path:
    """A vault that a process reads without the service, live and with a current graph."""
    root = _vault(tmp_path, {}, graph=False)
    for rel, page in {
        MILL: _page("Tidewater Mill", "Grinds the flour", PRODUCT, 7, "Grinds the harbour flour.\n\n## Claim\n\nThe mill runs daily."),
        WHEEL_TALK: _page("Copper wheel ordered", "A wheel is due", TALK, 9, "The [[tidewater-mill]] waits."),
        QUARRY: QUARRY_PAGE,
        SEASON: _page("Coastal season advice", "Travel advice", {"type": "research-note", "status": "active"}, 15,
                      "Two coastal friends discussed autumn travel."),
        FRIEND: _page("Aria Vale", "A friend", {**PERSON, "relationship": "friend", "tags": "[coastal, travel]"}, 16,
                      "A coastal friend who discussed when to go.\n\n## Relations\n- relates_to [[coastal-season]]"),
    }.items():
        _write(root, rel, _text(page))
    _withhold(root, QUARRY, NEW, MOVED, ceiling=0)
    _reset_caches()
    _seed_live_recall(root)
    epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
    _current(root)
    return root


def _ask(root: Path, question: Callable[[Path], object], caller) -> object:
    with principal.request_scope(caller):
        return json.loads(json.dumps(question(root), default=str))


def _review_section(root: Path) -> dict:
    return review_context._graph_section(
        root, path=MILL, ref_resolver=review_context._ReferenceResolver(root), max_nodes=9, max_edges=9,
    )


#: Each read that asks `graph_context` for a restricted caller.
NEIGHBOURHOODS = {
    "the neighbourhood of a page": lambda root: commands.op_graph_context(root, path=MILL),
    "the neighbourhood of a query": lambda root: commands.op_graph_context(root, query="Tidewater Mill"),
    "a page with its context": lambda root: commands.op_connect_memory(root, operation="context", path=MILL),
    "the units of a page": lambda root: commands.op_connect_memory(root, operation="context", path=MILL, kinds=["claim"]),
    "the graph of a review item": _review_section,
}


@pytest.mark.parametrize("way", WRITES)
@pytest.mark.parametrize("asked", NEIGHBOURHOODS)
def test_a_neighbourhood_stays_while_the_graph_trails_a_withheld_page(tmp_path, asked, way):
    root, question, caller = _library(tmp_path), NEIGHBOURHOODS[asked], _external()
    before = _ask(root, question, caller)
    graph = before.get("graph", before)
    assert graph["available"] and graph["nodes"], "control: the caller is served a neighbourhood"
    if asked != "the units of a page":
        assert WHEEL_TALK in str(graph), "control: it holds the visible neighbour"
        assert QUARRY in str(_ask(root, question, OWNER)), "control: the withheld page is a neighbour too"
    assert _ask(root, question, caller) == before, "control: the same question has the same reply"

    _change_files(root, way)

    _trails(root, way)
    after = _ask(root, question, caller)
    assert not (apart := _apart(before, after)), apart
    assert not [word for word in WITHHELD_WORDS if word in str(after)]


@pytest.mark.parametrize("asked", NEIGHBOURHOODS)
def test_a_change_of_a_visible_page_still_stops_the_neighbourhood(tmp_path, asked):
    """Only a lag of withheld pages is no lag: rows of a page that the caller sees are never served stale."""
    root = _library(tmp_path)
    page = root / WHEEL_TALK
    page.write_text(page.read_text(encoding="utf-8").replace("The [[tidewater-mill]] waits.", "Nothing waits."), encoding="utf-8")
    freshness.on_files_changed(root, changed=[page])
    find.on_resolver_files_changed(root, [WHEEL_TALK], [])
    _change_files(root, "edit")

    after = _ask(root, NEIGHBOURHOODS[asked], _external())

    assert after.get("graph", after)["available"] is False


#: Each reply whose graph read is switched off for a restricted caller, with what only the graph gives the owner.
WITHOUT_GRAPH = {
    "search": (lambda root: commands.op_ask_memory(root, query="harbour flour", mode="hybrid"), WHEEL_TALK),
    "deep search": (
        lambda root: commands.op_ask_memory(root, query="harbour flour", mode="hybrid", deep=True, graph_enrich=True), '"graph"',
    ),
    "who is meant": (lambda root: commands.op_ask_memory(root, query="my two coastal friends", mode="hybrid"), '"resolved": [{'),
    "link suggestions": (
        lambda root: commands.op_connect_memory(
            root, operation="suggest-links", draft_title="Harbour", draft_body="The harbour flour of the coast",
        ), None,
    ),
    "relation suggestions": (
        lambda root: commands.op_connect_memory(root, operation="suggest-relations", path=WHEEL_TALK), None,
    ),
}


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("asked", WITHOUT_GRAPH)
def test_a_reply_without_a_graph_read_is_the_same_after_a_change_of_a_withheld_page(tmp_path, asked, way):
    (question, graph_only), root, caller = WITHOUT_GRAPH[asked], _library(tmp_path), _external()
    before = _ask(root, question, caller)
    assert before, "control: the caller gets a reply"
    if graph_only is not None:
        assert graph_only in json.dumps(_ask(root, question, OWNER)), "control: the graph serves the owner here"

    _change_files(root, way)

    after = _ask(root, question, caller)
    assert not (apart := _apart(before, after)), apart
    assert before == after
    assert not [word for word in WITHHELD_WORDS if word in str(after)]


def test_the_graph_opens_for_a_reader_from_whom_the_changed_page_is_withheld(tmp_path):
    root = _library(tmp_path)
    index = epistemic_graph.EpistemicGraphIndex(root)
    _change_files(root, "edit")

    with principal.request_scope(_external()):
        reader = egress.visible_page_filter(root)
        assert index.available(reader=reader) and not index.available()
        assert WHEEL_TALK in {neighbor.other_rel for neighbor in index.neighbors_for([MILL], keep=reader, reader=reader)}
        assert index.neighbors_for([MILL], keep=reader) == []
        by_path = {rel: SimpleNamespace(title=rel) for rel in (MILL, WHEEL_TALK)}
        listed, omitted = working_set.read_connections(root, [MILL], by_path=by_path, visible=reader, per_seed=5)[MILL]

    assert [connection.target_path for connection in listed] == [WHEEL_TALK] and omitted == 0, "no withheld one, no count"
