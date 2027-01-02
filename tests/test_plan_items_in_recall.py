"""A Planning item that was finished, renamed, archived or added is in the very next recall as it is now.

The save of a plan item moves no freshness key itself, so the index stood at the current key with the item's old title
and state until something else moved that key: another save, or the watcher once it read the item's files. Neither comes
in the cases here. Asked at once, the recall reads the changed items from the store; after the background pass, which
the save itself asks for, the index has them too. Invented collections and items only.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
from contextlib import closing
from typing import NamedTuple

import pytest
from record_fixtures import init_vault_without_lists
from test_changed_collections_leave_recall import Collections, _manifest
from test_collection_store_migration import stop_writer
from test_collection_store_writer import CID, OTHER, manifest_text
from test_deleted_pages_leave_recall import OWNER, _command, _freeze, _managed
from test_governance_egress import _external, _reset_caches
from test_managed_collections_migration import (
    coordinator_url,  # noqa: F401 - the vault fixture's dependency
)
from test_vault_store_default_migration import (  # noqa: F401 - a vault that can be moved
    _recording_backup,
    vault_root,
)
from test_vault_store_served import store_thread
from test_working_set_withheld_twins import _withhold

from evermatter import (
    context_catalogue,
    planning,
    record_governance,
    vault,
    view_lag,
    working_set_index,
    working_set_runtime,
)
from evermatter.collection_store import capability, runtime
from evermatter.governance.principal import request_scope
from evermatter.plan_memory import plan_memory
from evermatter.structured_collections import CollectionError
from evermatter.vault_store import default_migration
from evermatter.writer_lease import invoke_command

pytestmark = pytest.mark.timeout(300)  # a store with its whole service starts slowly on a busy machine

BASES = {"nested": "Knowledge Base/", "root": ""}


class Plan(NamedTuple):
    """One Planning collection, its four items by what happens to each, and the title and the item that are new then."""

    name: str
    ident: str
    finished: str
    renamed: str
    archived: str
    kept: str
    new_name: str
    added: str


#: A collection of each storage kind: one item's row names its own page, the other's only its key.
PLANS = {
    "markdown-items": Plan("Harbour Works", CID, "Resurface the slipway", "Replace the lantern", "Paint the ferry signs",
                           "Dredge the inner basin", "Rebuild the lantern room", "Survey the breakwater"),
    "sqlite": Plan("Mill Repairs", OTHER, "Regrind the runner stone", "Patch the flour bin", "Repaint the sack hoist",
                   "Clear the tail race", "Rebuild the flour store", "Grease the wind shaft"),
}


@pytest.fixture(params=[*BASES])
def layout(request) -> str:
    return request.param


@pytest.fixture
def kept(layout, vault_root, monkeypatch, caplog):  # noqa: F811
    """A store vault of the layout with its service: two plans of four items and a ledger."""
    yield from _with_plans(layout, vault_root, monkeypatch, caplog, items=slice(2, 6))


@pytest.fixture
def bare(layout, vault_root, monkeypatch, caplog):  # noqa: F811
    """The same vault, and no plan holds an item yet."""
    yield from _with_plans(layout, vault_root, monkeypatch, caplog, items=slice(0))


def _with_plans(layout: str, root, monkeypatch, caplog, items: slice):
    """Serve a store vault with the two plans, and with these of their named items.

    A store creates no plan that lives in files, and still has each one that the vault had before it became a store. So
    that plan is made here in a vault of files, which the default migration then moves, as an upgrade does.
    """
    # A pass that cannot read a plan leaves its items out and says why only here.
    caplog.set_level(logging.DEBUG, logger=working_set_index.__name__)
    init_vault_without_lists(root, vault_layout=layout)
    vault.resolve_vault()
    kept = Collections(root)
    kept.base = BASES[layout]
    plan_memory(root, "create", why="New.", **_new_plan(kept, "markdown-items"))
    for title in PLANS["markdown-items"][items]:
        plan_memory(root, "add", why="Agreed.", **_new_item(kept, "markdown-items", title))
    stop_writer()
    _recording_backup(monkeypatch, [])
    moved = default_migration.migrate_by_default(root, why="The vault becomes a store.")
    assert moved["collection_store"] == {"created": True, "collections_migrated": 1}, moved

    kept.live = True
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    monkeypatch.setattr(runtime.StoreServer, "_views_tick", lambda _server: 3600.0)
    with store_thread(root):
        kept.run("plan_memory", action="create", why="New.", **_new_plan(kept, "sqlite"))
        for title in PLANS["sqlite"][items]:
            _add(kept, "sqlite", title)
        kept.run("record_memory", action="create", manifest_path=_ledger(kept), why="New.",
                 manifest_text=_manifest("sqlite", "Crane log", "Lifts by the harbour crane."))
        kept.write_files()
        with _managed(root, monkeypatch):
            yield kept


def _recall(root, turn: str, caller=OWNER) -> dict:
    """A recall with room for the whole map, so an item that is not in it was left out for what it is."""
    with request_scope(caller):
        return invoke_command(_command("activate_context"), root, turn=turn, max_chars=8_000)


def _path(kept: Collections, strategy: str) -> str:
    return f"{kept.base}Planning/{PLANS[strategy].name}/_collection.md"


def _ledger(kept: Collections) -> str:
    return f"{kept.base}Records/Crane Log/_collection.md"


def _new_plan(kept: Collections, strategy: str) -> dict[str, str]:
    """What creates the plan of one storage kind."""
    plan = PLANS[strategy]
    text = manifest_text("planning", strategy).replace(CID, plan.ident).replace("title: Work\n", f"title: {plan.name}\n")
    return {"manifest_path": _path(kept, strategy), "manifest_text": text}


def _new_item(kept: Collections, strategy: str, title: str) -> dict[str, object]:
    return {"collection": _path(kept, strategy), "item": {
        "title": title, "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "week"}}


def _add(kept: Collections, strategy: str, title: str) -> None:
    kept.run("plan_memory", action="add", why="Agreed.", **_new_item(kept, strategy, title))


def _change(kept: Collections, strategy: str, title: str, /, **changes: str) -> None:
    rows = kept.run("plan_memory", action="query", collection=_path(kept, strategy))["rows"]
    [row] = [row for row in rows if row["title"] == title]
    # Not by the row's id: that binds the hash of what the caller sees, and where a governance rule exists the writer
    # refuses it for a plan whose items have pages.
    guards = kept.run("plan_memory", action="inspect", collection=_path(kept, strategy))["lifecycle_guards"]
    kept.run("plan_memory", action="update", collection=_path(kept, strategy), plan_id=row["plan_id"], why="It changed.",
             expected_item_version=row["item_version"], expected_container_hash=guards["expected_container_hash"],
             changes=changes)


def _change_all(kept: Collections, strategy: str) -> None:
    plan = PLANS[strategy]
    _change(kept, strategy, plan.finished, status="completed")
    _change(kept, strategy, plan.renamed, title=plan.new_name)
    _change(kept, strategy, plan.archived, status="completed", lifecycle="archived")
    _add(kept, strategy, plan.added)


def _fill(kept: Collections, monkeypatch, strategy: str, many: int) -> list[str]:
    """Add this many items of ordinary length, with no pass between their saves."""
    titles = [f"Renew mooring ring {number} along the east quay" for number in range(1, many + 1)]
    with monkeypatch.context() as held:
        _freeze(held)
        for title in titles:
            _add(kept, strategy, title)
        kept.write_files()
    return titles


def _pass(kept: Collections, monkeypatch, strategy: str) -> tuple[set[str], list[list[int]]]:
    """One pass of the index: the items it has then, and what each read of the store asked of this plan."""
    path, reads = _path(kept, strategy), []
    query, read_served = planning.query, runtime.read_served

    def one_read(root, work, **named):
        reads.append(set())
        return read_served(root, work, **named)

    def queried(root, collection, **asked):
        if getattr(collection, "path", None) == path:
            # A query calls itself once the store's collection is bound, so a page is told by where it begins.
            reads[-1].add((asked["continuation"], asked["limit"]))
        return query(root, collection, **asked)

    with monkeypatch.context() as held, closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        _freeze(held)
        held.setattr(runtime, "read_served", one_read)
        held.setattr(planning, "query", queried)
        index.update(freshness_stamp=working_set_runtime._live_stamp(kept.root))
        assert not index.plans_behind()
        return {anchor.title for anchor in index.anchors() if anchor.kind == "plan"}, [
            [limit for _begins, limit in read] for read in reads if read]


#: What opens or looks at a file, and what opens a store.
READERS = (open, os.open, os.stat, os.lstat, os.scandir, os.listdir, os.access, os.readlink, sqlite3.connect)


def _reads_of(work) -> list[str]:
    """Each look at a file and each call to a store that `work` makes on this thread."""
    found: list[str] = []

    def note(_frame, event, function):
        if event == "c_call" and (function in READERS or isinstance(
                getattr(function, "__self__", None), (sqlite3.Connection, sqlite3.Cursor))):
            found.append(function.__qualname__)

    former = sys.getprofile()
    sys.setprofile(note)
    try:
        work()
    finally:
        sys.setprofile(former)
    return found


def _listed(packet: dict, kept: Collections, strategy: str) -> dict[str, str | None]:
    """The plan items of one collection that the map lists, with the state it gives each."""
    ident = PLANS[strategy].ident
    folder = _path(kept, strategy).removesuffix("_collection.md")
    return {
        item["title"]: item.get("lifecycle_class") for item in packet["map"]["items"]
        if item.get("anchor_kind") == "plan" and (ident in item["ref"] or folder in f"{item['ref']} {item.get('path')}")
    }


def _said_of(said: object, title: str) -> list[dict]:
    """Each entry of a reply, at any depth, that has this title."""
    inner = said.values() if isinstance(said, dict) else said if isinstance(said, (list, tuple)) else ()
    found = [entry for part in inner for entry in _said_of(part, title)]
    return [said, *found] if isinstance(said, dict) and said.get("title") == title else found


def _as_open(said: object, title: str) -> list[dict]:
    """The entries with this title that call it current."""
    return [entry for entry in _said_of(said, title)
            if entry.get("lifecycle_class") == "live" or entry.get("lifecycle") == "active"]


@pytest.mark.parametrize("strategy", [*PLANS])
def test_a_changed_plan_item_reads_as_it_is_now_without_a_page_save(kept, monkeypatch, strategy):
    root, plan = kept.root, PLANS[strategy]
    kept.warm()
    before = _recall(root, "")
    other = next(name for name in PLANS if name != strategy)
    listed = _listed(before, kept, strategy)
    assert listed == dict.fromkeys((plan.finished, plan.renamed, plan.archived, plan.kept), "live"), "control"
    key = working_set_runtime._live_stamp(root)
    turns = ("", *(f"How far is the work: {title}?" for title in (plan.finished, plan.new_name)))
    with monkeypatch.context() as held:
        _freeze(held)
        _change_all(kept, strategy)
        assert working_set_runtime._live_stamp(root) == key, "control: no change here moves the freshness key"

        for files in kept.states_of_files():
            replies = {turn: _recall(root, turn) for turn in turns}
            packet = replies[""]
            listed = _listed(packet, kept, strategy)
            assert listed.keys() <= {plan.new_name, plan.kept} and {*listed.values()} <= {"live"}, (files, listed)
            assert packet["map"]["stale"] is True, "the added item is missing, and the reply says that the map is older"
            for turn, reply in replies.items():
                assert not _said_of(reply, plan.renamed) and not _said_of(reply, plan.archived), (files, turn)
                assert not _as_open(reply, plan.finished), (files, turn)

    # The release check serves a collection's rows once its files follow, so only now is what stands listed for certain.
    # A renamed item whose page takes the new name too is missing until the pass.
    assert plan.kept in listed and (strategy != "sqlite" or plan.new_name in listed)
    assert _listed(packet, kept, other) == _listed(before, kept, other)

    # The build that follows runs at the key of the last one, and has every change all the same.
    kept.warm()
    after = _recall(root, "")
    assert working_set_runtime._live_stamp(root) == key
    assert _listed(after, kept, strategy) == dict.fromkeys((plan.new_name, plan.kept, plan.added), "live")
    assert _listed(after, kept, other) == _listed(before, kept, other)
    named = _recall(root, turns[1])
    # An item with a page of its own is led to by its name. An item that is only a row leads to its plan.
    lead = plan.finished if strategy == "markdown-items" else plan.name
    assert _said_of(named["turn_slice"], lead) and not _as_open(named, plan.finished), named["turn_slice"]
    with closing(working_set_index.WorkingSetIndex(root)) as index:
        assert not index.plans_behind()


def test_the_save_of_a_plan_item_brings_the_index_to_it(kept, monkeypatch):
    """No recall comes between the saves and the pass, so only the saves can have asked for it."""
    kept.warm()
    _change_all(kept, "sqlite")
    kept.write_files()
    working_set_runtime.join_builds(kept.root)
    _freeze(monkeypatch)

    packet = _recall(kept.root, "")

    plan = PLANS["sqlite"]
    assert _listed(packet, kept, "sqlite") == dict.fromkeys((plan.new_name, plan.kept, plan.added), "live")
    assert packet["map"]["stale"] is False and "index_stale" not in packet["generation"]


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
@pytest.mark.parametrize("code, behind", [("QUERY_DEADLINE", True), ("PLAN_RESPONSE_TOO_LARGE", False)])
def test_a_plan_that_the_pass_could_not_read_stays_behind(kept, monkeypatch, caplog, code, behind):
    """A failed read recorded as done would call the old items current. One reply can never hold a plan that is too
    large, so that one is as read as it gets: called behind, it would have every recall ask for a pass."""
    kept.warm()
    root, plan, path = kept.root, PLANS["sqlite"], _path(kept, "sqlite")
    query = planning.query

    def refused(asked_root, collection, **asked):
        if getattr(collection, "path", None) == path:
            raise CollectionError(code, "This read gave no items.")
        return query(asked_root, collection, **asked)

    with monkeypatch.context() as held:
        _freeze(held)
        _change(kept, "sqlite", plan.renamed, title=plan.new_name)
        kept.write_files()
        caplog.clear()
        with closing(working_set_index.WorkingSetIndex(root)) as index:
            with monkeypatch.context() as failing:
                failing.setattr(planning, "query", refused)
                index.update(freshness_stamp=working_set_runtime._live_stamp(root))
            assert index.plans_behind() == ({path} if behind else set())
            titles = {anchor.title for anchor in index.anchors() if anchor.kind == "plan"}
        assert [record for record in caplog.records if record.levelno == logging.WARNING and path in record.getMessage()]
        assert (plan.renamed in titles) == behind, "a plan that could not be read keeps what the index had of it"
        if not behind:
            return
        packet = _recall(root, "")
        assert packet["map"]["stale"] is True
        assert _listed(packet, kept, "sqlite").keys() == {plan.finished, plan.new_name, plan.archived, plan.kept}

    kept.warm()
    with closing(working_set_index.WorkingSetIndex(root)) as index:
        assert not index.plans_behind()


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_only_the_request_of_a_planning_save_asks_for_the_pass(kept, monkeypatch):
    """Saves of records come in bursts, and so do the commits of an import, which no request waits for."""
    kept.warm()
    asked: list[object] = []
    monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda root, **_kwargs: asked.append(root))

    kept.run("record_memory", action="append", collection=_ledger(kept), why="Seen.", item={
        "observed_on": "2026-07-15", "status": "jib cracked"})
    assert asked == [], "a save of a record asked for a pass"

    _add(kept, "sqlite", PLANS["sqlite"].added)
    assert len(asked) == 1, "the save of a plan item asks once"

    asked.clear()
    with request_scope(OWNER):
        kept.on_store(lambda writer: writer.append_record(
            OTHER, item={"title": "Oil the sluice gate", "kind": "outcome"}, why="Brought in."))
    assert asked == [], "a commit without a request asked for a pass"
    _recall(kept.root, "")
    assert asked, "the next recall finds the index behind, and asks"


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_asking_for_the_pass_reads_no_file_and_no_store(kept, monkeypatch):
    """The ask runs on the store's own thread, where every other save would wait for what it reads."""
    kept.warm()
    schedule, asks = working_set_runtime.schedule_after_write, []
    monkeypatch.setattr(working_set_runtime, "schedule_after_write",
                        lambda root: asks.append(_reads_of(lambda: schedule(root))))

    _add(kept, "sqlite", PLANS["sqlite"].added)

    assert asks == [[]]
    kept.write_files()
    working_set_runtime.join_builds(kept.root)
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        assert PLANS["sqlite"].added in {anchor.title for anchor in index.anchors()}, "control: that was the ask"
    assert _reads_of(kept.root.exists), "control: a look at a file is seen"
    with closing(sqlite3.connect(":memory:")) as held:
        assert _reads_of(lambda: held.execute("SELECT 1").fetchone()), "control: a read of a store is seen"


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
@pytest.mark.parametrize("strategy", [*PLANS])
def test_a_plan_too_large_for_one_reply_has_all_its_items_in_recall(kept, monkeypatch, strategy):
    """One reply holds about eighty items of this length. A plan of more had none in recall."""
    plan = PLANS[strategy]
    added = _fill(kept, monkeypatch, strategy, 116)

    titles, reads = _pass(kept, monkeypatch, strategy)

    assert titles == {*added, *(title for one in PLANS.values() for title in one[2:6])}
    assert reads == [[50], [50], [50]], "the store's own work waits for one page, never for the whole plan"
    kept.warm()
    # The pages of the plan are read in the order of their names, and this one is the last.
    named = _recall(kept.root, f"How far is the work: {plan.finished}?")
    lead = plan.finished if strategy == "markdown-items" else plan.name
    assert _said_of(named["turn_slice"], lead), named["turn_slice"]


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_a_plan_over_the_bound_keeps_its_first_items_and_the_log_says_so(kept, monkeypatch, caplog):
    most, path = working_set_index.MAX_PLAN_ITEMS, _path(kept, "sqlite")
    added = _fill(kept, monkeypatch, "sqlite", most + 1)
    ordered, after = [], None
    while len(ordered) < len(added) + 4:
        found = kept.run("plan_memory", action="query", collection=path, lifecycle="active", columns=["title"],
                         limit=100, continuation=after)
        ordered += [row["title"] for row in found["rows"]]
        after = found.get("continuation")
        assert after or len(ordered) == len(added) + 4, "control: the plan has every item"
    caplog.clear()

    titles, reads = _pass(kept, monkeypatch, "sqlite")

    assert titles - {*PLANS["markdown-items"][2:6]} == {*ordered[:most]}
    assert reads == [[50]] * (most // 50)
    said = f"the first {most} of the {len(ordered)} active items of {path}"
    assert [record for record in caplog.records if record.levelno == logging.WARNING and said in record.getMessage()]


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_a_restricted_reader_does_not_hear_of_a_plan_it_may_not_see(kept, monkeypatch):
    hidden, shown = _path(kept, "sqlite"), _path(kept, "markdown-items")
    _withhold(kept.root, hidden, ceiling=0)
    _reset_caches()
    kept.warm()
    before = _recall(kept.root, "", _external())
    assert _listed(before, kept, "markdown-items") and not _listed(before, kept, "sqlite"), "control"
    _freeze(monkeypatch)

    _change_all(kept, "sqlite")
    kept.write_files()
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        assert index.plans_behind() == {hidden}
    after = _recall(kept.root, "", _external())
    assert after["map"] == before["map"] and after["generation"] == before["generation"]

    _change_all(kept, "markdown-items")
    kept.write_files()
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        assert index.plans_behind() == {hidden, shown}
    later = _recall(kept.root, "", _external())
    assert "map" not in later or later["map"]["stale"] is True
    plan = PLANS["markdown-items"]
    for title in (plan.finished, plan.renamed, plan.archived):
        assert not _as_open(later, title), title


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_a_map_behind_the_index_by_a_plan_is_told_to_those_who_may_see_the_plan(kept, monkeypatch):
    """The rows of the map mirror the plans from the index, so they trail an index that followed a plan already."""
    hidden = _path(kept, "sqlite")
    _withhold(kept.root, hidden, ceiling=0)
    _reset_caches()
    kept.warm()
    before = _recall(kept.root, "", _external())
    assert not _listed(before, kept, "sqlite"), "control"
    _freeze(monkeypatch)

    _change_all(kept, "sqlite")
    kept.write_files()
    with (
        closing(working_set_index.WorkingSetIndex(kept.root)) as index,
        closing(context_catalogue.ContextCatalogue(kept.root)) as catalogue,
    ):
        index.update(freshness_stamp=working_set_runtime._live_stamp(kept.root))
        assert not index.plans_behind(), "control: the index has the plan as it is now"

        def withheld(visible) -> bool:
            return view_lag.catalogue_only_withheld(kept.root, catalogue, index, visible, registry_visible=False)

        assert withheld(lambda path: path != hidden)
        assert not withheld(lambda path: True), "a reader who may see the plan is told"
    after = _recall(kept.root, "", _external())
    assert after["map"] == before["map"] and after.get("limits") == before.get("limits")


@pytest.mark.parametrize("layout", ["nested"], indirect=True)
def test_an_item_that_the_store_has_no_more_is_absent(kept):
    """The one answer that tells a missing item from one that stands as the index read it."""
    path = _path(kept, "sqlite")
    rows = kept.run("plan_memory", action="query", collection=path)["rows"]
    held = {row["plan_id"]: row["item_version"] for row in rows}

    found = record_governance.stored_plan_items(kept.root, path, {**held, "no-such-item": "1"})

    assert found == {key: (version, None) for key, version in held.items()}
