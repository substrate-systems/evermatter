"""What recall says of a Planning item after its save has answered, in the cases that a review of that work found.

The first part has a test for each defect that the review found. The second part guards lines that no other test
noticed when they were broken. The last test draws plans and changes from a fixed seed and compares recall with the
store and with an index built anew. Invented collections and items only.
"""

# ruff: noqa: F811 - the vault fixture of the other module is a parameter here
from __future__ import annotations

import dataclasses
import json
import random
import sqlite3
import threading
import time
from collections import Counter
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
import test_deleted_pages_leave_recall as pages
from test_changed_collections_leave_recall import Collections
from test_deleted_pages_leave_recall import _freeze
from test_governance_egress import EXTERNAL, RULE_ID, SCOPE_ID, _external, _reset_caches
from test_plan_items_in_recall import (  # noqa: F401 - the vault fixture and what it depends on
    PLANS,
    _add,
    _change,
    _change_all,
    _listed,
    _new_item,
    _new_plan,
    _path,
    _recall,
    _said_of,
    bare,
    coordinator_url,
    kept,
    layout,
    vault_root,
)
from test_relation_endpoints import _served
from test_working_set_withheld_twins import _withhold

from evermatter import (
    doctor,
    plan_row_release,
    planning,
    record_governance,
    working_set_index,
    working_set_runtime,
)
from evermatter.collection_store import runtime
from evermatter.collection_store.connection import CollectionStoreError
from evermatter.collection_store.preview import bound_writer
from evermatter.governance.principal import request_scope
from evermatter.structured_collections import CollectionError
from evermatter.working_set_resolve import anchor_visible

pytestmark = pytest.mark.timeout(300)  # a store with its whole service starts slowly on a busy machine
nested = pytest.mark.parametrize("layout", ["nested"], indirect=True)
#: The keys of items that a rule hides before they are there.
KEYS = ("11111111-1111-4111-8111-111111111111", "33333333-3333-4333-8333-333333333333")
#: Moves with every recall, whatever the recall says.
OWN_NAME = "served_context_id"


def _rows(kept, strategy: str) -> list[dict]:
    return kept.run("plan_memory", action="query", collection=_path(kept, strategy), lifecycle="all")["rows"]


def _open_titles(kept, strategy: str) -> set[str]:
    return {row["title"] for row in _rows(kept, strategy)
            if row["lifecycle"] == "active" and row["status"] not in ("completed", "cancelled")}


def _update(kept, strategy: str, plan_id: str, **changes: str) -> None:
    """Change one item by its key, so an archived one and one of two with the same words can be changed too."""
    [row] = [row for row in _rows(kept, strategy) if row["plan_id"] == plan_id]
    guards = kept.run("plan_memory", action="inspect", collection=_path(kept, strategy))["lifecycle_guards"]
    kept.run("plan_memory", action="update", collection=_path(kept, strategy), plan_id=plan_id, why="It changed.",
             expected_item_version=row["item_version"], expected_container_hash=guards["expected_container_hash"],
             changes=changes)


def _without_name(packet: dict) -> dict:
    return json.loads(json.dumps({key: value for key, value in packet.items() if key != OWN_NAME}, default=str))


def _pass(kept) -> None:
    """One pass of the index alone, at the key of now."""
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        index.update(freshness_stamp=working_set_runtime._live_stamp(kept.root))


def _hide(kept, strategy: str, title: str) -> None:
    """Withhold one item of a plan that stays readable: by its page, or by its key where it has no page."""
    page = _path(kept, strategy).replace("_collection.md", f"Items/{title}.md")
    _withhold(kept.root, page, ceiling=0)
    if strategy == "sqlite":
        [row] = [row for row in _rows(kept, strategy) if row["title"] == title]
        scope = kept.root / kept.base / "_Governance/scopes/patterns.yaml"
        by_page, by_key = f'paths: ["{page}"]', f"refs:\n- exomem://plan/{PLANS[strategy].ident}/{row['plan_id']}"
        text = scope.read_text(encoding="utf-8")
        assert by_page in text, "control"
        scope.write_text(text.replace(by_page, by_key), encoding="utf-8")
    _reset_caches()


def _withhold_beforehand(kept, strategy: str, hidden: dict[str, str]) -> None:
    """Withhold items of a plan that stays readable, by title and key, before they are there: by page and by key."""
    pages_of_items = _path(kept, strategy).replace("_collection.md", "Items/")
    paths = ", ".join(f'"{pages_of_items}{title}.md"' for title in hidden)
    refs = ", ".join(f'"exomem://plan/{PLANS[strategy].ident}/{key}"' for key in hidden.values())
    for name, text in (
        ("scopes/patterns.yaml", f"id: {SCOPE_ID}\nname: Withheld\npaths: [{paths}]\nrefs: [{refs}]\n"),
        ("rules/patterns-external.yaml",
         f'id: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: {EXTERNAL}\nceiling: 0\n'),
    ):
        file = kept.root / kept.base / "_Governance" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"governance_version: 1\n{text}", encoding="utf-8")
    _reset_caches()


def _busy(*_args, **_named):
    raise CollectionStoreError("COLLECTION_STORE_BUSY", "The store is busy.")


class _Bound:
    """The store's writer for a request that the store is bound to: it decides its rows for that request's caller."""

    def __init__(self, root) -> None:
        self.root, self.read_served = root, runtime.read_served

    def released_item_keys(self, collection_id: str, keys: frozenset[str]) -> frozenset[str]:
        return self.read_served(
            self.root, lambda: bound_writer(self.root).released_item_keys(collection_id, keys), queue=True)


def _rests(kept, monkeypatch) -> bool:
    """Whether the vault's background slot runs out of builds. One that asks for its own next build never does."""
    for _look in range(1200):
        with working_set_runtime._CACHE_LOCK:
            if kept.root.absolute() not in working_set_runtime._BUILDS:
                return True
        time.sleep(0.05)
    _freeze(monkeypatch)  # or the end of the test would wait for it without end
    return False


def _forget_what_was_read(kept) -> None:
    """Take from the index the record of what its last build read of each plan."""
    with closing(sqlite3.connect(working_set_index.WorkingSetIndex(kept.root).path)) as sidecar:
        sidecar.execute("DELETE FROM index_meta WHERE key = 'plan_heads'")
        sidecar.commit()


def _add_as(kept, strategy: str, title: str, key: str) -> None:
    kept.run("plan_memory", action="add", why="Agreed.", plan_id=key, **_new_item(kept, strategy, title))


def _change_state(kept, strategy: str, title: str, status: str) -> None:
    _change(kept, strategy, title, status=status)


def _said(packet: dict) -> dict:
    """A reply without what names it or the state of the vault. A save moves that, whoever may read what it saved."""
    said = _without_name(packet)
    said.pop("continuity", None)
    for name in ("freshness_key", "index_generation"):
        said.get("generation", {}).pop(name, None)
    return said


@contextmanager
def _without_the_store(kept, monkeypatch):
    """A process whose writer is not admitted: each build in it, and one runs at once, misses the store's collections."""
    with monkeypatch.context() as held:
        held.setattr(runtime, "read_served", _busy)
        held.setattr(runtime, "writer_admitted", lambda _root: False)
        _pass(kept)
        with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
            assert index.plan_heads() is None and index.store_unread(), "control"
        yield


def _asked(kept, monkeypatch, store: _Bound | None) -> dict:
    """What the restricted caller is told once the builds that his recalls ask for are through, in a request that is
    bound to this store or to none."""
    with monkeypatch.context() as held:
        if store is not None:
            held.setattr(plan_row_release, "bound_writer", lambda _root: store)
        for _turn in range(4):
            packet = _recall(kept.root, "", _external())
            assert _rests(kept, monkeypatch), "the slot asks for its own next build"
    return _said(packet)


def _behind(kept) -> frozenset[str]:
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        return index.plans_behind()


# ---------------------------------------------------------------- defects


@nested
@pytest.mark.parametrize(("strategy", "bound"), [("markdown-items", False), ("sqlite", False), ("sqlite", True)])
def test_a_change_of_a_hidden_item_in_a_plan_that_is_shown_is_not_told(kept, monkeypatch, strategy, bound):
    """Catches a lag that is asked per plan: the owner finishes an item that is hidden from a caller who may read its
    plan, and the caller's recall has no map until the next pass, which is a sign that a hidden thing changed.

    An item without a page is decided by the store. A recall that the store is not bound to names none to such a
    caller, so there no change of one is a lag for him."""
    plan = PLANS[strategy]
    seen = {plan.renamed, plan.archived, plan.kept} if strategy == "markdown-items" or bound else set()
    if bound:
        monkeypatch.setattr(plan_row_release, "bound_writer", lambda _root: _Bound(kept.root))
    _hide(kept, strategy, plan.finished)
    kept.warm()
    _recall(kept.root, "", _external())
    before = _without_name(_recall(kept.root, "", _external()))
    assert _listed(before, kept, strategy).keys() == seen, "control"
    assert _without_name(_recall(kept.root, "", _external())) == before, "control: nothing changed, nothing differs"
    _freeze(monkeypatch)

    _change(kept, strategy, plan.finished, status="completed")

    after = _without_name(_recall(kept.root, "", _external()))
    assert "map" in after, after["abstention"]
    assert after == before

    _add(kept, strategy, plan.added)
    if strategy == "markdown-items":
        kept.write_files()  # an item with a page is there for him once its page is
    later = _without_name(_recall(kept.root, "", _external()))
    if seen:
        assert "map" not in later or later["map"]["stale"] is True, "an item that the caller may read is missing"
    else:
        assert later == before


@pytest.mark.parametrize("built", [False, True], ids=["before-the-first-build", "after-it"])
@pytest.mark.parametrize(("strategy", "bound", "opened"), [
    ("markdown-items", False, False), ("markdown-items", False, True),
    ("sqlite", False, False), ("sqlite", True, False), ("sqlite", True, True)])
def test_hidden_items_change_nothing_in_the_reply_to_a_caller_who_may_read_their_plan(
        bare, monkeypatch, strategy, bound, opened, built):
    """A plan holds nothing, or one open item. It gets a hidden item, then one more, and that one gets a long history.
    Catches a reply to the caller that differs then by a word or by a missing part: a lag that is told, or no map.

    Before the first build nothing records what the index has of a plan, and the owner is told of each one that holds
    an item. After it the caller asks twice: before the next build has read the change, and when it has."""
    plan, path = PLANS[strategy], _path(bare, strategy)
    hidden = dict(zip((plan.finished, plan.added), KEYS, strict=True))
    _withhold_beforehand(bare, strategy, hidden)
    bare.warm()
    if not built:
        _forget_what_was_read(bare)
    store = _Bound(bare.root)

    def after(*saves) -> list[dict]:
        """What the caller is told after these saves, whole. What the owner is told is checked here."""
        told = []
        with monkeypatch.context() as held:
            _freeze(held)  # the recalls ask for the builds, not the saves
            for save, *named in saves:
                save(bare, strategy, *named)
            titles = _open_titles(bare, strategy)
            if built:
                assert _behind(bare) == ({path} if saves else set()), "control"
                told.append(_asked(bare, monkeypatch, store if bound else None))
            bare.write_files()
        if built:
            assert _listed(bare.warm(), bare, strategy).keys() == titles and not _behind(bare)
            return [*told, _asked(bare, monkeypatch, store if bound else None)]
        with _without_the_store(bare, monkeypatch):
            assert _behind(bare) == ({path} if titles else set())
            assert not titles or _recall(bare.root, "")["map"]["stale"] is True
            return [_asked(bare, monkeypatch, store if bound else None)]

    *_earlier, before = after(*([(_add, plan.kept)] if opened else []))
    if built or not opened:
        assert "map" in before, before["abstention"]
        assert _listed(before, bare, strategy).keys() == ({plan.kept} if opened else set()), "control"
        assert before["map"]["stale"] is False, "control"
    else:
        assert "map" not in before or before["map"]["stale"] is True, "an item that the caller may read is missing"

    first, second = hidden.items()
    history = [(_change_state, second[0], status) for status in ("completed", "planned") * 9]
    for saves in ([(_add_as, *first)], [(_add_as, *second)], history):
        for told in after(*saves):
            assert ("map" in told) == ("map" in before), told.get("abstention")
            assert told == before


@nested
@pytest.mark.parametrize("strategy", [*PLANS])
def test_an_index_without_a_record_is_behind_for_a_caller_only_in_what_he_may_read(kept, monkeypatch, strategy):
    """The index has the items of each plan, from before anything recorded what it read, and its next build misses the
    store. Catches a caller who loses his map though the index has all that he may read as it is now, and one who is
    not told of a change that he may read."""
    plan, store = PLANS[strategy], _Bound(kept.root)
    _hide(kept, strategy, plan.finished)
    _change(kept, strategy, plan.archived, status="completed", lifecycle="archived")
    kept.write_files()
    kept.warm()
    _forget_what_was_read(kept)
    with _without_the_store(kept, monkeypatch):
        before = _asked(kept, monkeypatch, store)
    assert "map" in before, before["abstention"]
    assert _listed(before, kept, strategy).keys() == {plan.renamed, plan.kept}, "control"

    for title, shown in ((plan.finished, False), (plan.renamed, True)):
        with monkeypatch.context() as held:
            _freeze(held)
            _change(kept, strategy, title, status="completed")
            for files in kept.states_of_files():
                told = _asked(kept, monkeypatch, store)
                assert shown or told == before, files
    # An item with a page of its own is told of once that page is written: until then it is released to nobody.
    assert "map" not in told or told["map"]["stale"] is True


@nested
def test_the_owner_sees_which_plan_recall_waits_for_and_since_when(kept, monkeypatch):
    """The page of an item does not arrive, so its plan stays behind, and no reply says which plan that is. Catches a
    doctor that does not name it, that counts from the latest build, or that still names it once the page is there."""
    plan, path = PLANS["markdown-items"], _path(kept, "markdown-items")
    kept.warm()
    _freeze(monkeypatch)
    assert doctor._check_plans_behind(kept.root) is None, "control"

    _add(kept, "markdown-items", plan.added)  # nothing writes its page yet
    first = datetime(2099, 1, 1, tzinfo=UTC)
    with monkeypatch.context() as held:
        held.setattr(working_set_index, "datetime", SimpleNamespace(now=lambda _zone: first))
        _pass(kept)
    _pass(kept)

    assert _behind(kept) == {path}, "control"
    check = doctor._check_plans_behind(kept.root)
    assert check.status == "warn" and f"{path}, since {first.isoformat()}" in check.message
    for caller in ((), (_external(),)):
        assert "2099-01-01" not in json.dumps(_recall(kept.root, "", *caller), default=str), "the doctor alone says it"

    kept.write_files()
    _pass(kept)
    assert not _behind(kept) and doctor._check_plans_behind(kept.root) is None


@pytest.mark.parametrize("hidden", [True, False])
def test_an_item_that_a_build_adds_during_a_recall_is_decided_by_the_store(kept, monkeypatch, hidden):
    """A recall has read which items its caller may see, and then a build adds one. Catches an item that is missing from
    what was read taken for one that its plan's page admits: a hidden title would reach what a turn can name. Catches
    too an item that is kept from a caller who may read it."""
    plan, path, who = PLANS["sqlite"], _path(kept, "sqlite"), _external()
    if hidden:
        _withhold_beforehand(kept, "sqlite", {plan.added: KEYS[0]})
    kept.warm()
    _freeze(monkeypatch)
    store = _Bound(kept.root)
    monkeypatch.setattr(plan_row_release, "bound_writer", lambda _root: store)
    caller = plan_row_release.PagesWithPlanRows(lambda _page: True, plan_row_release.PlanRowRelease(kept.root, who))

    def seen() -> dict[str, tuple]:
        with closing(working_set_index.WorkingSetIndex(kept.root)) as index, request_scope(who):
            return {row.title: (row, anchor_visible(row, caller)) for row in index.anchors()
                    if row.anchor_id.startswith(working_set_index.plan_anchor_id(path, ""))}

    assert {title: shown for title, (_row, shown) in seen().items()} == dict.fromkeys(plan[2:6], True), "control"
    _add_as(kept, "sqlite", plan.added, KEYS[0])
    _pass(kept)

    row, shown = seen()[plan.added]
    assert shown is not hidden
    with request_scope(who):
        for ref in (None, f"evermatter://plan/{plan.ident}/{KEYS[1]}"):
            unknown = dataclasses.replace(row, anchor_id=working_set_index.plan_anchor_id(path, KEYS[1]), ref=ref)
            assert not anchor_visible(unknown, caller), "no index has it, and it has no page of its own"


@nested
def test_a_new_item_in_a_hidden_place_is_not_told_before_its_page_is_there(kept, monkeypatch):
    """Catches a page that the vault does not hold yet taken for one that the caller may see: his recall would lose
    its map with the owner's save, though the item's place is hidden from him."""
    plan, strategy = PLANS["markdown-items"], "markdown-items"
    _withhold(kept.root, _path(kept, strategy).replace("_collection.md", f"Items/{plan.added}.md"), ceiling=0)
    _reset_caches()
    kept.warm()
    _recall(kept.root, "", _external())
    before = _without_name(_recall(kept.root, "", _external()))
    assert _listed(before, kept, strategy).keys() == {*plan[2:6]}, "control"
    with monkeypatch.context() as held:
        _freeze(held)
        _add(kept, strategy, plan.added)
        assert _behind(kept) == {_path(kept, strategy)}, "control"
        assert _without_name(_recall(kept.root, "", _external())) == before
        kept.write_files()
    kept.warm()
    assert plan.added in _listed(_recall(kept.root, ""), kept, strategy), "control: the owner has it"
    assert plan.added not in _listed(_recall(kept.root, "", _external()), kept, strategy), "control: it is hidden"


@nested
def test_a_restricted_recall_reads_the_history_of_a_plan_only_while_the_plan_is_behind(kept, monkeypatch):
    """Catches an answer to "may this caller know of the change" that is paid when nothing changed."""
    plan, path = PLANS["markdown-items"], _path(kept, "markdown-items")
    _hide(kept, "markdown-items", plan.finished)
    kept.warm()
    changes, asked = record_governance.stored_plan_changes, []

    def noted(root, manifest, since):
        asked.append(manifest)
        return changes(root, manifest, since)

    monkeypatch.setattr(record_governance, "stored_plan_changes", noted)
    _recall(kept.root, "", _external())
    assert asked == []
    _freeze(monkeypatch)
    _change(kept, "markdown-items", plan.finished, status="completed")
    _recall(kept.root, "")
    assert asked == [], "an owner sees every change"
    _recall(kept.root, "", _external())
    assert {*asked} == {path}


@nested
def test_finished_items_do_not_push_an_open_one_out_of_a_recall_that_calls_itself_current(kept, monkeypatch):
    """A plan keeps its finished items until somebody archives them, and a pass keeps so many active ones and no more.
    Catches a pass that lets finished ones take the places of open ones, which are then on no map in a reply that says
    that it is current. The bound is made small here, so that the test is quick."""
    monkeypatch.setattr(working_set_index, "MAX_PLAN_ITEMS", 8)
    done = [f"Stow the old rope number {number}" for number in range(12)]
    with monkeypatch.context() as held:
        _freeze(held)
        for title in done:
            _add(kept, "sqlite", title)
            _change(kept, "sqlite", title, status="completed")
        kept.write_files()
    kept.warm()

    packet = _recall(kept.root, "")

    is_open = _open_titles(kept, "sqlite")
    assert len(is_open) == 4, "control: fewer open items than the bound"
    assert packet["map"]["stale"] is False and _listed(packet, kept, "sqlite").keys() == is_open


@nested
@pytest.mark.parametrize("strategy", [*PLANS])
def test_an_open_item_stays_when_one_with_the_same_words_is_finished(kept, strategy):
    """Two items differ only in capital letters, which the store takes as two. Catches an anchor id made of the title:
    one item is finished, and the open one is gone from recall for good, in a reply that says that it is current."""
    words = ("Oil the twin gears", "Oil the Twin Gears")
    for title in words:
        _add(kept, strategy, title)
    kept.write_files()
    ids = {row["title"]: row["plan_id"] for row in _rows(kept, strategy)}
    assert ids[words[0]] != ids[words[1]], "control: two items"
    for done, still in (words, words[::-1]):
        _update(kept, strategy, ids[done], status="completed")
        kept.write_files()
        kept.warm()
        packet = _recall(kept.root, "")
        assert packet["map"]["stale"] is False, "control"
        assert {*words} & _listed(packet, kept, strategy).keys() == {still}, f"of the two only {still} is open"
        _update(kept, strategy, ids[done], status="planned")


@nested
def test_the_first_index_after_the_upgrade_does_not_show_old_items_when_its_build_missed_the_store(kept, monkeypatch):
    """The first pass after the upgrade ran while the store was busy: it keeps the rows of before and records no state.
    Catches a recall that takes "no record" for "nothing changed" and shows a finished, a renamed and an archived item
    as they were, though it can read the store itself."""
    kept.warm()
    plan = PLANS["sqlite"]
    _forget_what_was_read(kept)  # an index from before the record

    _freeze(monkeypatch)
    with monkeypatch.context() as held:
        held.setattr(runtime, "read_served", _busy)
        _pass(kept)
    _change_all(kept, "sqlite")
    kept.write_files()

    packet = _recall(kept.root, "")

    listed = _listed(packet, kept, "sqlite")
    assert packet["map"]["stale"] is True
    assert plan.kept in listed, "control"
    assert not {plan.finished, plan.renamed, plan.archived} & listed.keys(), listed


def test_a_vault_of_files_shows_a_changed_item_as_it_is_now(tmp_path, monkeypatch):
    """Catches, in a vault without a store, a recall right after the save that calls a renamed item by its old name and
    lists a finished one as open. Either is left out until the pass, in a reply that says that the map is older."""
    root, _call = _served(tmp_path, monkeypatch)
    held = Collections(root)
    held.base, plan = "Knowledge Base/", PLANS["markdown-items"]
    held.run("plan_memory", action="create", why="New.", **_new_plan(held, "markdown-items"))
    for title in plan[2:6]:
        _add(held, "markdown-items", title)
    with pages._managed(root, monkeypatch):
        pages._watched(root)
        held.warm()
        assert _listed(_recall(root, ""), held, "markdown-items").keys() == {*plan[2:6]}, "control"
        _freeze(monkeypatch)
        _change(held, "markdown-items", plan.finished, status="completed")
        _change(held, "markdown-items", plan.renamed, title=plan.new_name)

        listed = _listed(_recall(root, ""), held, "markdown-items")

        assert plan.kept in listed, "control"
        assert not {plan.finished, plan.renamed} & listed.keys(), listed


@nested
def test_a_recall_that_misses_a_new_item_says_so_until_the_items_page_is_written(kept, monkeypatch):
    """The pass has read a new item, whose page is not written yet, so the release check keeps the item from the recall.
    Catches a recall that says that it is current then: an open item is missing without a word. The plan stays behind
    until the page is there. Catches too a pass that asks for the next one because of that, and so never ends."""
    kept.warm()
    plan = PLANS["markdown-items"]
    _add(kept, "markdown-items", plan.added)
    assert _rests(kept, monkeypatch), "the slot asks for its own next build"
    for _turn in range(3):
        packet = _recall(kept.root, "")
        assert _rests(kept, monkeypatch), "the slot asks for its own next build"

    assert packet["map"]["stale"] or plan.added in _listed(packet, kept, "markdown-items")


@nested
def test_a_plan_that_no_pass_can_read_does_not_keep_the_map_from_the_other_saves(kept, monkeypatch):
    """One plan changed and cannot be read any more, so it stays behind for good. Catches a map that waits for a build
    that has read every plan: it would never have an item that was added to another plan."""
    kept.warm()
    _recall(kept.root, "")
    broken, whole = PLANS["markdown-items"], PLANS["sqlite"]
    with monkeypatch.context() as held:
        _freeze(held)
        _change(kept, "markdown-items", broken.renamed, title=broken.new_name)
    query, path = planning.query, _path(kept, "markdown-items")

    def refused(root, collection, **asked):
        if getattr(collection, "path", None) == path:
            raise CollectionError("INVALID_PLAN", "This plan cannot be read.")
        return query(root, collection, **asked)

    monkeypatch.setattr(planning, "query", refused)
    _add(kept, "sqlite", whole.added)
    for _turn in range(2):
        assert _rests(kept, monkeypatch), "the slot asks for its own next build"
        packet = _recall(kept.root, "")

    assert _behind(kept) == {path}, "control"
    assert packet["map"]["stale"] is True and whole.added in _listed(packet, kept, "sqlite")


@nested
def test_a_reopened_item_is_in_the_next_recall_again(kept, monkeypatch):
    """An item is finished and, after a recall, opened again. Catches a recall that serves the map of the one before,
    which took the item off it, so that the open item is missing until the next pass, though the index has its row."""
    kept.warm()
    plan = PLANS["sqlite"]
    _freeze(monkeypatch)
    _change(kept, "sqlite", plan.finished, status="completed")
    kept.write_files()
    assert plan.finished not in _listed(_recall(kept.root, ""), kept, "sqlite"), "control"
    _change(kept, "sqlite", plan.finished, status="planned")
    kept.write_files()

    assert plan.finished in _listed(_recall(kept.root, ""), kept, "sqlite")


@nested
def test_a_recall_that_cannot_compare_the_plans_does_not_call_itself_current(kept, monkeypatch):
    """The read of the plans' states fails in a recall, by a fault made here. Catches a recall that takes that for "no
    plan has changed": it calls a renamed item by its old name and says that it is current."""
    kept.warm()
    plan = PLANS["sqlite"]
    _freeze(monkeypatch)
    _change(kept, "sqlite", plan.renamed, title=plan.new_name)
    kept.write_files()

    def failed(_root):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(record_governance, "stored_plan_heads", failed)

    packet = _recall(kept.root, "")

    assert packet["map"]["stale"] is True and not _listed(packet, kept, "sqlite"), "nothing is known of the items"


# ---------------------------------------------------------------- what no other test noticed


@nested
def test_a_title_with_a_link_waits_for_the_pass_that_reads_its_link(kept, monkeypatch):
    """Only a pass reads the links of a title as the caller may see them. Catches a recall that says such a title from
    the store as it stands there, with the name of a page that the caller may not know."""
    kept.warm()
    plan, hidden = PLANS["sqlite"], "Quarry Ledger Nine"
    with monkeypatch.context() as held:
        _freeze(held)
        _change(kept, "sqlite", plan.renamed, title=f"Settle the bill of [[{hidden}]]")
        kept.write_files()
        for turn in ("", f"How far is the work: Settle the bill of {hidden}?"):
            packet = _recall(kept.root, turn)
            assert packet["map"]["stale"] is True and hidden not in str(packet["map"]), turn
            assert hidden not in str(packet["turn_slice"]), turn
        with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
            index.follow_the_plans()
            assert not [anchor for anchor in index.anchors() if hidden in anchor.title], "its links are not read yet"
    kept.warm()
    assert any(title.startswith("Settle the bill of") for title in _listed(_recall(kept.root, ""), kept, "sqlite"))


@nested
@pytest.mark.parametrize("strategy", [*PLANS])
def test_a_turn_that_names_an_archived_item_finds_none_before_and_after_the_pass(kept, monkeypatch, strategy):
    """Catches a row of an archived item that recall keeps for a turn with its name until the pass drops it."""
    kept.warm()
    plan = PLANS[strategy]
    turn = f"How far is the work: {plan.archived}?"
    assert _said_of(_recall(kept.root, turn), plan.archived), "control: the turn finds it while it is open"
    with monkeypatch.context() as held:
        _freeze(held)
        _change(kept, strategy, plan.archived, status="completed", lifecycle="archived")
        kept.write_files()
        assert not _said_of(_recall(kept.root, turn), plan.archived)
        with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
            index.follow_the_plans()
            assert plan.archived not in {anchor.title for anchor in index.anchors()}
    kept.warm()
    assert not _said_of(_recall(kept.root, turn), plan.archived)


@nested
@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_commit_while_the_pass_reads_the_plan_leaves_the_index_behind(kept, monkeypatch, moment):
    """The save comes between the read of the plan's state and the read of its items, or right after its items were
    read. Catches a pass that records a state which it did not read: the new item is then missing for good."""
    kept.warm()
    _freeze(monkeypatch)
    read, added = working_set_index._planning_rows, []

    def raced(root, manifest, rel, borrowed):
        if rel != _path(kept, "sqlite") or added:
            return read(root, manifest, rel, borrowed)
        added.append("Set the new stone")
        rows = read(root, manifest, rel, borrowed) if moment == "after" else None
        saver = threading.Thread(target=_add, args=(kept, "sqlite", added[0]))
        saver.start()
        saver.join(60)
        assert not saver.is_alive(), "the save waited for the pass"
        return read(root, manifest, rel, borrowed) if rows is None else rows

    with monkeypatch.context() as held, closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        held.setattr(working_set_index, "_planning_rows", raced)
        index.rebuild(freshness_stamp=working_set_runtime._live_stamp(kept.root))  # reads each plan once
        has_it = added[0] in {anchor.title for anchor in index.anchors()}

    assert has_it == (moment == "before"), "control: each moment is another case"
    assert _behind(kept) == {_path(kept, "sqlite")}
    kept.write_files()
    assert _recall(kept.root, "")["map"]["stale"] is True
    _pass(kept)
    assert not _behind(kept)


@nested
def test_a_pass_that_missed_the_store_leaves_a_changed_plan_behind(kept, monkeypatch):
    """Catches a pass that could read no collection, kept the rows of before and records the state of now for them."""
    kept.warm()
    _freeze(monkeypatch)
    _change_all(kept, "sqlite")
    kept.write_files()

    with monkeypatch.context() as held:
        held.setattr(runtime, "read_served", _busy)
        _pass(kept)

    assert _behind(kept) == {_path(kept, "sqlite")}
    packet, plan = _recall(kept.root, ""), PLANS["sqlite"]
    assert packet["map"]["stale"] is True
    assert not {plan.finished, plan.renamed, plan.archived} & _listed(packet, kept, "sqlite").keys()


@nested
def test_a_process_that_cannot_reach_the_plans_says_so_and_asks_for_no_pass(kept, monkeypatch):
    """The last pass missed the store, and this process may still not read collections. Catches a recall that calls that
    index current, and one that asks for a pass each time, which can bring nothing."""
    kept.warm()
    _freeze(monkeypatch)
    _change_all(kept, "sqlite")
    kept.write_files()

    with monkeypatch.context() as held:
        held.setattr(runtime, "read_served", _busy)
        _pass(kept)
    monkeypatch.setattr(runtime, "writer_admitted", lambda _root: False)
    asked: list[object] = []
    monkeypatch.setattr(
        working_set_runtime, "_schedule_build", lambda root, **named: named.get("job") or asked.append(root))

    state, index, stale = working_set_runtime.ensure_index(
        kept.root, freshness_stamp=working_set_runtime._live_stamp(kept.root))

    assert (state, stale) == (working_set_runtime.READY, True)
    index.close()
    assert asked == []


@nested
def test_an_item_with_a_status_that_nobody_knows_stays_open(kept):
    """A vault may take one of its own statuses away again. Catches a recall that takes an item with an unknown status
    for a finished one, and drops it from the open plans."""
    from evermatter import planning_values

    classes = planning_values.PlanningValues(kept.root, server_side=True)
    assert classes.planning_class("moored-elsewhere") is None, "control"
    said = {status: working_set_index._plan_candidate(
        {"title": "Moor the barge", "status": status, "lifecycle": "active"}, "Moor the barge", classes,
        anchor_id="plan:a#b", path="a", ref=None, source_signature="1").lifecycle
        for status in ("planned", "moored-elsewhere", "completed", "cancelled")}
    assert said == {"planned": "active", "moored-elsewhere": "active", "completed": "archived", "cancelled": "archived"}


@nested
def test_a_plan_whose_page_is_too_large_is_read_in_smaller_ones(kept, monkeypatch):
    """Catches a pass that gives up on a plan when one reply cannot hold a whole page of its items."""
    path, query, asked = _path(kept, "sqlite"), planning.query, []

    def small(root, collection, **named):
        if getattr(collection, "path", None) == path:
            asked.append(named["limit"])
            if named["limit"] > 3:
                raise CollectionError("PLAN_RESPONSE_TOO_LARGE", "This reply holds three items.")
        return query(root, collection, **named)

    kept.warm()
    _freeze(monkeypatch)
    _add(kept, "sqlite", PLANS["sqlite"].added)
    with monkeypatch.context() as held:
        held.setattr(planning, "query", small)
        _pass(kept)
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        titles = {anchor.title for anchor in index.anchors()}
    assert max(asked) > 3 >= min(asked), "control"
    assert _open_titles(kept, "sqlite") <= titles and not _behind(kept)


@nested
def test_a_plan_that_the_store_has_no_more_leaves_the_next_recall(kept, monkeypatch):
    """Catches a recall that compares only the plans that are still there, and lists the items of one that is gone."""
    kept.warm()
    _freeze(monkeypatch)
    gone, heads, items = _path(kept, "sqlite"), record_governance.stored_plan_heads, record_governance.stored_plan_items
    monkeypatch.setattr(record_governance, "stored_plan_heads",
                        lambda root: {path: head for path, head in heads(root).items() if path != gone})
    monkeypatch.setattr(record_governance, "stored_plan_items",
                        lambda root, path, held: {} if path == gone else items(root, path, held))

    packet = _recall(kept.root, "")

    assert packet["map"]["stale"] is True
    assert not _listed(packet, kept, "sqlite") and len(_listed(packet, kept, "markdown-items")) == 4


@nested
def test_a_recall_before_the_pass_has_the_whole_row_that_the_pass_gives(kept, monkeypatch):
    """Catches a renamed item that recall corrects in part: its new title with the words or the state of before."""
    kept.warm()
    _freeze(monkeypatch)
    plan, titles = PLANS["sqlite"], (PLANS["sqlite"].finished, PLANS["sqlite"].new_name, PLANS["sqlite"].kept)
    _change(kept, "sqlite", plan.finished, status="completed")
    _change(kept, "sqlite", plan.renamed, title=plan.new_name)
    kept.write_files()

    def said(index) -> dict:
        return {anchor.title: dataclasses.asdict(anchor) | {"terms": sorted(anchor.terms)} for anchor in index.anchors()
                if anchor.title in titles}

    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        index.follow_the_plans()
        before = said(index)
    _pass(kept)
    with closing(working_set_index.WorkingSetIndex(kept.root)) as index:
        after = said(index)
    assert before.keys() == {*titles}
    differ = {(title, name) for title in titles for name, value in before[title].items() if after[title][name] != value}
    assert not differ


# ---------------------------------------------------------------- drawn changes

#: Open items of one drawn plan. The map has a size, and says how many entries it leaves out: more would not fit in it.
MOST_OPEN = 5


class _Drawn:
    """Plans that change as a seed says, with what recall may say of them. The store is asked for what is true."""

    def __init__(self, kept, monkeypatch, seed: int) -> None:
        self.kept, self.monkeypatch, self.draw = kept, monkeypatch, random.Random(seed)
        self.number, self.compared, self.made = 0, Counter(), []

    def _title(self) -> str:
        self.number += 1
        return f"{self.draw.choice(('Mend', 'Tar', 'Haul', 'Sound'))} drawn timber {self.number}"

    def change(self) -> None:
        """One change of one item through the real command. Its words never differ from another item's in case only."""
        draw, strategy = self.draw, self.draw.choice([*PLANS])
        rows = {name: _rows(self.kept, name) for name in PLANS}
        used = {row["title"] for held in rows.values() for row in held}
        row = draw.choice(rows[strategy])
        still_open = [one for one in rows[strategy]
                      if one["lifecycle"] == "active" and one["status"] not in ("completed", "cancelled")]
        if draw.random() < 0.25 and len(still_open) < MOST_OPEN:
            title = self._title()
            _add(self.kept, strategy, title)
            self.made.append(("add", strategy, title))
            return
        does = draw.choice(("finish", "drop", "archive", "rename", "take a former name", "hurry"))
        if len(still_open) >= MOST_OPEN:
            row, does = draw.choice(still_open), draw.choice(("finish", "drop", "archive"))
        if row["lifecycle"] == "archived" or row["status"] in ("completed", "cancelled"):
            does = draw.choice(("reopen", "reopen", "archive" if row["lifecycle"] == "active" else "reopen"))
        former = sorted({title for _does, _strategy, title in self.made} - used)
        changes = {
            "finish": {"status": "completed"},
            "drop": {"status": "cancelled"},
            "archive": {"status": "completed", "lifecycle": "archived"},
            "rename": {"title": self._title()},
            "take a former name": {"title": draw.choice(former) if former else self._title()},
            "hurry": {"priority": "high" if row["priority"] != "high" else "low"},
            "reopen": {"status": "planned", "lifecycle": "active"},
        }[does]
        if does == "archive" and row["status"] == "completed":
            del changes["status"]
        if does == "reopen" and row["lifecycle"] == "active":
            del changes["lifecycle"]
        _update(self.kept, strategy, row["plan_id"], **changes)
        self.made.append((does, strategy, row["title"]))

    def compare(self, *, behind: bool) -> dict:
        """One recall of the whole map and one with a drawn name, against the store."""
        rows = {name: _rows(self.kept, name) for name in PLANS}
        titles = {row["title"] for held in rows.values() for row in held if row["lifecycle"] == "active"}
        packet, said = _recall(self.kept.root, ""), {}
        for strategy in PLANS:
            is_open = {row["title"] for row in rows[strategy]
                       if row["lifecycle"] == "active" and row["status"] not in ("completed", "cancelled")}
            said[strategy] = listed = _listed(packet, self.kept, strategy)
            assert listed.keys() <= is_open, (self.made, strategy, listed.keys() - is_open)
            assert behind or listed.keys() == is_open, (
                is_open - listed.keys(), strategy, packet["map"].get("overflow"), self.made)
            assert {*listed.values()} <= {"live"}, (self.made, listed)
            self.compared["titles behind" if behind else "titles after a pass"] += len(listed)
        assert packet["map"]["stale"] is behind, self.made
        named = self.draw.choice([*sorted(titles), *(title for _does, _strategy, title in self.made)])
        reply = _recall(self.kept.root, f"How far is the work: {named}?")
        for strategy in PLANS:
            for title in {title for _does, held, title in self.made if held == strategy} - titles:
                assert not _said_of(reply, title), (self.made, named, title)
        self.compared["turns with a name"] += 1
        return said

    def round(self) -> None:
        """Some changes with no pass, a recall after each, then a pass, and the same index built anew."""
        with self.monkeypatch.context() as held:
            _freeze(held)
            for _change_number in range(self.draw.randint(1, 4)):
                self.change()
                if self.draw.random() < 0.7:
                    self.kept.write_files()
                self.compare(behind=True)
        self.kept.write_files()
        self.kept.warm()
        with closing(working_set_index.WorkingSetIndex(self.kept.root)) as index:
            assert not index.plans_behind(), self.made
            held = {anchor.title for anchor in index.anchors() if anchor.kind == "plan" and anchor.lifecycle == "active"}
            assert held == {title for name in PLANS for title in _open_titles(self.kept, name)}, self.made
            passed = sorted(map(repr, index.anchors()))
        said = self.compare(behind=False)
        with closing(working_set_index.WorkingSetIndex(self.kept.root)) as index:
            index.rebuild(freshness_stamp=working_set_runtime._live_stamp(self.kept.root))
            assert sorted(map(repr, index.anchors())) == passed, self.made
        self.kept.warm()
        assert self.compare(behind=False) == said, self.made
        self.compared["indexes built anew"] += 1


@nested
def test_drawn_changes_read_as_the_store_has_them(kept, monkeypatch):
    drawn = _Drawn(kept, monkeypatch, seed=20_261)
    kept.warm()
    for _round in range(3):
        drawn.round()
    assert drawn.compared["indexes built anew"] == 3 and len(drawn.made) >= 3
    assert drawn.compared["titles behind"] > 10 and drawn.compared["titles after a pass"] > 30, drawn.compared
