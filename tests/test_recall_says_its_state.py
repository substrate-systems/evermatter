"""A recall from rows that are older than the vault says so, and names the state that the rows were built from.

A process answers from the map it holds or, when it holds none, from the index and the catalogue. After a save both can
be older than the vault, and the reply has the same marks. Before, only the held map had them: a process that built its
map from older rows named the state of today. Every background pass is switched off here once both followed the vault.
"""

from __future__ import annotations

import json
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from test_deleted_pages_leave_recall import (  # noqa: F401 - `served` is a fixture
    NEW,
    REWRITTEN,
    _freeze,
    _recall,
    _set,
    served,
)
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the store fixtures' dependency
)
from test_store_mode_skill_fold import stored  # noqa: F401 - the store-mode vault
from test_vault_store_migration import vault  # noqa: F401 - the store fixtures' dependency

from evermatter import context_catalogue, context_views, working_set_index, working_set_runtime
from evermatter.vault_store import read

pytestmark = pytest.mark.timeout(300)  # a vault with a store starts slowly on a busy machine


def _hold_no_map() -> None:
    with context_views._OWNER_MAPS_LOCK:
        context_views._OWNER_MAPS.clear()


def test_a_map_from_older_rows_names_the_state_of_those_rows(served, monkeypatch):  # noqa: F811
    """Catches the marks of today on older rows, in the reply and in the map that the process keeps for the next one."""
    before = served.warm()["generation"]
    with closing(working_set_index.WorkingSetIndex(served.root)) as index:
        assert index.freshness_stamp() == before["freshness_key"], "control: the reply names the state of its rows"
    with closing(context_catalogue.ContextCatalogue(served.root)) as catalogue:
        assert json.loads(catalogue.mirrored_activation_token())[1] == before["index_generation"], "control"
    assert (read.recorded_revision(before["freshness_key"]) is None) is (served.writer is None), "a store names its revision"
    _freeze(monkeypatch)
    _set(served, REWRITTEN, "summary", NEW)

    def marks() -> tuple:
        packet = _recall(served.root, "")
        said = packet["generation"]
        return packet["map"]["stale"], said.get("index_stale"), said["freshness_key"], said["index_generation"]

    older = (True, True, before["freshness_key"], before["index_generation"])
    assert marks() == older, "from the map of before the save"
    _hold_no_map()
    assert marks() == older, "from a map of the older rows"
    assert marks() == older, "from that map again"
    _set(served, REWRITTEN, "summary", "Counts the spring herring")
    assert marks() == older, "from that map, after one more save"


def test_a_catalogue_built_behind_an_index_build_records_its_state(served):  # noqa: F811
    """Catches a first build that names no state: the next recall then says that rows which follow the vault are old."""
    served.warm()
    with closing(working_set_index.WorkingSetIndex(served.root)) as index:
        current = index.freshness_stamp()
    with closing(context_catalogue.ContextCatalogue(served.root)) as catalogue:
        catalogue.reset()
        assert catalogue.readable() and not catalogue.built(), "control: the next fold is the first build"

    context_catalogue.follow_index_build(served.root)
    working_set_runtime.join_builds(served.root)

    with closing(context_catalogue.ContextCatalogue(served.root)) as catalogue:
        assert catalogue.built() and catalogue.freshness_stamp() == current != "", "the first build names its state"
    _hold_no_map()
    packet = _recall(served.root, "")
    assert packet["generation"]["freshness_key"] == current and "index_stale" not in packet["generation"], packet["generation"]
    assert packet["map"]["stale"] is False


def _recorded(served) -> set[str]:  # noqa: F811
    """The states that the index and the catalogue say their rows are of."""
    with (
        closing(working_set_index.WorkingSetIndex(served.root)) as index,
        closing(context_catalogue.ContextCatalogue(served.root)) as catalogue,
    ):
        return {index.freshness_stamp(), catalogue.freshness_stamp()}


def _save_with_no_build(served, monkeypatch) -> str:  # noqa: F811
    """Save once while no build can start, as when the worker stops there. Returns the state before the save."""
    older = served.warm()["generation"]["freshness_key"]
    with monkeypatch.context() as stopped:
        _freeze(stopped)
        _set(served, REWRITTEN, "summary", NEW)
    assert older in _recorded(served), "control: the rows are still said to be of the state before the save"
    return older


def test_a_recall_that_the_door_answered_from_older_rows_gets_its_builds(served, monkeypatch):  # noqa: F811
    """Catches a vault that stays behind its last save because the door, which answers each recall, can build nothing,
    and a worker that builds again for every such recall although a build runs or came through."""
    older = _save_with_no_build(served, monkeypatch)
    asked, schedule = [], working_set_runtime.schedule_after_write
    monkeypatch.setattr(working_set_runtime, "schedule_after_write", lambda root, **how: asked.append(root) or schedule(root, **how))

    def asks(state: str) -> int:
        asked.clear()
        working_set_runtime.follow_lag(served.root, state)
        return len(asked)

    held, release = threading.Event(), threading.Event()
    working_set_runtime._schedule_build(served.root, job=lambda: held.set() or release.wait(60), label="held")
    try:
        assert held.wait(60)
        assert asks(older) == 0, "a job of this vault runs, and what follows it may bring the rows forward"
    finally:
        release.set()
        working_set_runtime.join_builds(served.root)
    assert older in _recorded(served), "control: that job brought nothing forward"
    assert asks("the state of another day") == 0, "the rows moved on after that recall"
    with monkeypatch.context() as unmanaged:
        unmanaged.setattr(working_set_runtime, "_managed", lambda: False)
        assert asks(older) == 0, "a process that serves nobody updates in its next request"

    assert asks(older) == 1
    working_set_runtime.join_builds(served.root)
    assert older not in _recorded(served), "the index and the catalogue follow the save"
    assert asks(older) == 0, "a second recall from before that build asks for nothing"


def test_a_fold_that_failed_is_asked_for_again_by_the_next_recall(served, monkeypatch):  # noqa: F811
    """Catches recalls that call their rows old until the next save: the map that was built of those rows is the one for
    this state, so no recall found it wrong and none asked for the fold again."""
    older = _save_with_no_build(served, monkeypatch)
    with monkeypatch.context() as broken:
        broken.setattr(context_catalogue.ContextCatalogue, "update", lambda *_args, **_options: {"unavailable": True})
        for _turn in range(4):
            said = _recall(served.root, "")["generation"]
            working_set_runtime.join_builds(served.root)
        assert said.get("index_stale") is True and said["freshness_key"] == older, "control: no fold came through"
    held_for, _owner = next(reversed(context_views._OWNER_MAPS.values()))
    assert held_for[5] is True, "control: the held map was built of older rows, for the state of now"

    assert served.warm()["generation"]["freshness_key"] != older


def _key(revision: int) -> str:
    """The recorded state of a store, as a recall makes it."""
    return working_set_runtime._key_text((read._stamped_triple(12, revision, "7"), "rules", "access"))


@pytest.mark.parametrize(("indexed", "folded", "live", "named"), [
    (_key(9), _key(10), _key(11), _key(9)),
    (_key(10), _key(9), _key(11), _key(9)),
    (_key(9), _key(11), _key(11), _key(9)),
    (_key(11), _key(9), _key(11), _key(9)),
    ("files of Monday", "files of Tuesday", "files of Tuesday", "files of Monday"),
    ("files of Tuesday", "files of Monday", "files of Tuesday", "files of Monday"),
], ids=[
    "the index is older", "the catalogue is older", "a new fold over an older index", "a new index and an older fold",
    "files: a new fold over an older index", "files: a new index and an older fold",
])
def test_the_older_of_the_two_states_counts(monkeypatch, tmp_path, indexed, folded, live, named):
    index = SimpleNamespace(freshness_stamp=lambda: indexed, close=lambda: None)
    monkeypatch.setattr(working_set_index, "WorkingSetIndex", lambda _root: index)
    catalogue = SimpleNamespace(freshness_stamp=lambda: folded, mirrored_activation_token=lambda: "[1, 4, 77]")

    def built_at(unlisted: bool) -> tuple:
        prepared = SimpleNamespace(root=tmp_path, catalogue=catalogue, unlisted=unlisted)
        return context_views._built_at(prepared, live, 5)

    assert built_at(unlisted=True) == (4, named)
    assert built_at(unlisted=False) == (5, live), "control: rows that follow the vault are of the request's own state"
