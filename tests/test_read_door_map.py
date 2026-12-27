"""What the read door adds for a read of the vault map: when it asks the engine at all, and what it keeps for the filter.

``native/test_read_door_map.py`` asks the real engine.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing

import pytest

from evermatter import (
    context_catalogue,
    context_views,
    read_door,
    read_door_map,
    read_door_serve,
    read_engine_recall_state,
    working_set_index,
)
from evermatter.governance.principal import invocation_scope, owner_principal, request_scope
from evermatter.read_door_serve import Pass
from evermatter.read_engine_client import EngineReply

pytestmark = pytest.mark.skipif(os.name == "nt", reason="no read door runs on Windows")

ITEM = {"ref": "evermatter://memory/a", "kind": "anchor", "title": "Lamp", "description": "", "path": "Knowledge Base/Lamp.md",
        "state": {"text": "It burns.", "path": "Knowledge Base/Oil.md"}}
REPLY = {"ref": "evermatter://map", "state": "ready", "generation": "1f", "stale": True, "items": [ITEM],
         "continuation": None, "membership_graph": "available"}


@pytest.fixture
def owner():
    with request_scope(owner_principal(surface="mcp")), invocation_scope():
        yield


def why(call, *args):
    """Why the door leaves this read to the worker."""
    with pytest.raises(Pass) as passed:
        call(*args)
    return passed.value.reason


def answer(*paths):
    return EngineReply("served", None, REPLY, [{"path": path} for path in paths])


@pytest.mark.parametrize(("command", "path", "asked"), [
    ("read_memory", "evermatter://map", True), ("read_memory", "evermatter://map/unfiled", False),
    ("read_memory", "evermatter://map/topic/lamps", False), ("read_memory", "Knowledge Base/Lamp.md", False),
    ("read_memory", None, False), ("ask_memory", "evermatter://map", False),
])
def test_only_a_read_of_the_map_itself_is_framed_as_one(command, path, asked):
    assert read_door_map.asked(command, {"path": path}) is asked


def test_a_map_that_python_makes_in_another_way_is_not_asked_of_the_engine(vault, owner, monkeypatch):
    """Catches a map from an index that its owner switched off, and one that files pages by a registry with a fault."""
    monkeypatch.setattr(read_engine_recall_state, "map_frame_state", lambda _root, managed: {"files": {"catalogue": "c"}})
    assert read_door_map.frame_state(vault)[1] == ["c"]
    with monkeypatch.context() as patch:
        patch.setenv(working_set_index.DISABLE_ENV, "1")
        assert why(read_door_map.frame_state, vault) == "surface"
    whole = context_views.CallerView.current(vault)
    for name in ("domains_admitted", "projects_admitted", "carriers_admitted", "homes_admitted"):
        with monkeypatch.context() as patch:
            patch.setattr(context_views.CallerView, "current", lambda _root, one=name: context_views.replace(whole, **{one: False}))
            assert why(read_door_map.frame_state, vault) == "surface", name


def test_the_filter_serves_what_the_engine_compiled_for_this_request_alone(vault, owner):
    """Catches a map that leaves without its items, and one that names a page whose release nobody decided."""
    caller = context_views.CallerView.current(vault)
    for paths in ((), (ITEM["path"],), (ITEM["state"]["path"],)):
        assert why(read_door_map.compiled, vault, answer(*paths)) == "unrecorded", paths
    assert context_views.pinned_items(vault, REPLY, caller) == []
    read_door_map.compiled(vault, answer(ITEM["path"], ITEM["state"]["path"], "Knowledge Base/Lender.md"))
    assert context_views.pinned_items(vault, REPLY, caller) == [ITEM]
    assert context_views.pinned_items(vault, {**REPLY, "generation": "2f"}, caller) == []


@pytest.mark.parametrize(("item", "reason"), [
    ({"kind": "anchor", "anchor_kind": "resource"}, "unrecorded"), ({"kind": "anchor"}, "unrecorded"),
    ({"kind": "collection"}, "unrecorded"), ({"kind": "anchor", "anchor_kind": "plan", "path": ""}, "unrecorded"),
    ({"kind": "topic"}, None), ({"kind": "anchor", "anchor_kind": "project"}, None),
], ids=["a resource", "an anchor", "a collection", "a plan with an empty path", "a topic", "a project"])
def test_only_a_topic_and_a_project_may_name_no_page(vault, owner, item, reason):
    """Catches an item that leaves although nobody can look up whether its page may."""
    reply = {**REPLY, "items": [ITEM, {"ref": "evermatter://memory/b", "title": "Oil", "description": "", **item}]}
    records = [{"path": ITEM["path"]}, {"path": ITEM["state"]["path"]}]
    if reason is None:
        read_door_map.compiled(vault, EngineReply("served", None, reply, records))
    else:
        assert why(read_door_map.compiled, vault, EngineReply("served", None, reply, records)) == reason


def switched(monkeypatch, **modes):
    for name in read_door.COMMANDS:
        monkeypatch.setenv(f"EVERMATTER_READ_DOOR_{name.upper()}", modes.get(name, "off"))


def named(routes, page, tool="read_page"):
    """The name under which a page read over MCP and one over REST go to the door."""
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": {"page": page}}}
    return (routes.command({"path": "/mcp"}, json.dumps(call).encode()),
            routes.command({"path": "/api/read_memory"}, json.dumps({"path": page}).encode()))


def test_the_map_goes_by_its_own_switch(monkeypatch):
    """Catches a map that comes from the engine because page reads do, and a page read that does because the map does."""
    page = "Knowledge Base/Lamp.md"
    switched(monkeypatch, read_memory="on")
    assert named(read_door_serve.routes(), page)[0] == "read_memory"
    for spelling in ("evermatter://map", "exomem://map"):
        assert named(read_door_serve.routes(), spelling) == (None, None)

    switched(monkeypatch, read_memory="shadow", read_memory_map="on")
    assert named(read_door_serve.routes(), "evermatter://map")[0] == read_door.MAP
    assert named(read_door_serve.shadowed(), "evermatter://map") == (None, None)
    assert named(read_door_serve.routes(), page) == (None, None)
    assert named(read_door_serve.shadowed(), page) == ("read_memory", "read_memory")

    switched(monkeypatch, read_memory_map="shadow")
    held = read_door_serve.shadowed()
    assert not read_door_serve.routes() and held.may_take({"method": "POST", "path": "/mcp"})
    assert named(held, "evermatter://map") == (read_door.MAP, read_door.MAP)
    assert named(held, page) == named(held, "evermatter://map/unfiled") == (None, None)
    assert read_door.Routes.from_json(held.as_json()) == held
    assert held.command({"path": "/mcp"}, b"[") is held.command({"path": "/api/read_memory"}, b"[") is None

    switched(monkeypatch)
    assert not read_door_serve.routes() and not read_door_serve.shadowed()


def test_a_map_that_was_withdrawn_leaves_the_page_reads_on(monkeypatch):
    switched(monkeypatch, read_memory="on", read_memory_map="on")
    routes, copied = read_door_serve.routes([read_door.MAP]), read_door_serve.shadowed([read_door.MAP])
    assert named(routes, "evermatter://map")[0] is None and named(routes, "Knowledge Base/Lamp.md")[0] == "read_memory"
    assert named(copied, "evermatter://map")[0] == read_door.MAP


def test_a_launcher_and_a_door_of_an_earlier_release_get_no_map_by_mistake():
    """Catches routes that an earlier release cannot read, and a map that such routes ask for as a page."""
    old = read_door.Routes.from_json({"tools": {"read_page": "read_memory"}, "paths": {"/api/read_memory": "read_memory"}})
    assert named(old, "evermatter://map") == (None, None)
    assert named(old, "Knowledge Base/Lamp.md") == ("read_memory", "read_memory")


def test_the_door_signs_with_the_workers_key_and_makes_none(vault):
    """Catches a check with another key than the worker's, and a door that writes into the worker's catalogue."""
    path = context_catalogue.sidecar_path(vault)
    held = path.exists()
    assert read_door_map.signature(vault) is None and path.exists() is held
    secret = context_catalogue.ContextCatalogue(vault).secret()
    assert read_door_map.signature(vault)("ab") == context_views._sign(secret, "ab")
    with closing(sqlite3.connect(path)) as store, store:
        store.execute("DELETE FROM catalogue_meta WHERE key = 'continuation_secret'")
    assert read_door_map.signature(vault) is None
