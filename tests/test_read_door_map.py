"""What the read door adds for a read of the vault map: when it asks the engine at all, and what it keeps for the filter.

``native/test_read_door_map.py`` asks the real engine.
"""

from __future__ import annotations

import os

import pytest

from evermatter import context_views, read_door_map, read_engine_recall_state, working_set_index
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
