"""The engine saves a row as Python does: the same rows in every table of the store, and the same stored result.

Each call below goes to the public tool of a Python server on a store-mode vault. The store is copied as the call finds
it and again as its transaction leaves it. The engine then saves the same call on the first copy, with the clock and the
ids that Python's own rows show (`src/record/proof.rs`), and Python's own check of the chain reads what it left. A call
that the engine does not take must come back by the name below.

Run it with ``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_record_saves.py``. It builds the engine's
test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import closing, contextmanager, nullcontext, suppress
from copy import deepcopy
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from fastmcp import Client
from test_collection_store_s1_gate import _until as until
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import (
    CID,
    HARBOR,
    LINKED,
    LINKS,
    PILOTS,
    PUBLIC,
    WORKS,
    call,
    collection,
)
from test_read_engine import built_engine, engine, pinned, release, runtime_dir  # noqa: F401
from test_read_page_parity import save, vault_root  # noqa: F401
from test_save_protocol import client, grant  # noqa: F401

from evermatter import (
    __version__,
    capabilities,
    public_surface,
    read_engine_client,
    save_protocol,
    save_state_records,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import (
    capability,
    chain,
    connection,
    history,
    native_operands,
    tokens,
    typed_storage,
    version_sources,
    views,
    writer,
)
from evermatter.governance.principal import owner_principal, request_scope

pytestmark = pytest.mark.timeout(900)

DRIVER = "record::proof::save_the_captures"
RECORDS, PLANNING = "Knowledge Base/Records", "Knowledge Base/Planning"
HARBOR_WHY, PLAN_WHY = "An invented vessel.", "An invented aim."
#: The register of vessels with dates for the agenda, indexes over its cells, whose keys the engine's functions make, and
#: two fields whose names differ in case only.
VESSELS = HARBOR.replace("item_schema:", """dated: {starts: built, ends: moored, state: rig}
indexes:
  by_when:
    keys: [{field: moored}, {field: tons}]
item_schema:""").replace("    note: {type: string}\n", "    note: {type: string}\n    Note: {type: string}\n")
TODAY = dt.datetime.now(dt.UTC).date().isoformat()
#: A register whose rows may lack a part of their natural key, with projects and a page for each saved view.
BOOK = f"{RECORDS}/Tide book/_collection.md"
TIDES = (HARBOR.replace(CID, "00000000-0000-4000-8000-0000000000b0").replace("title: Harbor works", "title: Tide book\nprojects: [Piers, Alpha]\ndated: {due: built}")
         .replace("natural_key: [vessel]", "natural_key: [vessel, built, crew]")
         .replace("note: {type: string}\n---", "note: {type: string}\nviews:\n  Large crews:\n    query: {columns: [vessel, crew]}\n---"))

#: The vault's own kinds and statuses. A phase may lie under a phase, so only the rule against a circle keeps two apart.
VALUES = """schema_version: 1
entries:
  kind.phase:
    attributes: {parents: [outcome, phase]}
  status.handed-over:
    attributes: {class: done}
"""
#: A plan with a due day and somebody who is asked, and one with no more than the fields that every plan has.
WORK, WORK_ID = f"{PLANNING}/Harbor plan/_collection.md", "00000000-0000-4000-8000-0000000000c0"
CORE = ["kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent"]
PLAN = f"""---
type: collection
exomem_id: {WORK_ID}
title: Harbor plan
semantic_profile: planning
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
dated: {{due: due}}
follow_up: {{owner: assignee, deferred_until: put_off, vault_owner_default: true}}
item_schema:
  natural_key: [title]
  fields:
    title: {{type: string, required: true}}
    {"".join(f"{name}: {{type: string}}{chr(10)}    " for name in CORE)}window_start: {{type: date}}
    window_end: {{type: date}}
    due: {{type: datetime}}
    put_off: {{type: date}}
    assignee: {{type: string}}
    Assignee: {{type: string}}
    results: {{type: array, items: {{type: link}}}}
---
"""
SMALL = f"{PLANNING}/Pier plan/_collection.md"
SMALL_PLAN = (re.sub(r"dated:.*\n|follow_up:.*\n|    (window_\w+|due|put_off|assignee|Assignee|results):.*\n", "", PLAN)
              .replace(WORK_ID, "00000000-0000-4000-8000-0000000000c1").replace("Harbor plan", "Pier plan"))


class Case(NamedTuple):
    """One call, and the reason why the engine gives it back; None is an equal save."""

    name: str
    tool: str
    #: A parent or an area is named by the case that made it, as `@name`.
    args: dict[str, Any]
    reason: str | None = None
    #: The row that the call names by its id, the id as it was before that row's last edit, or the save it corrects.
    row: str | None = None
    is_stale: bool = False
    corrects: str | None = None
    #: The refused case whose item the call goes on from.
    held: str | None = None


def edit(name: str, row: str, reason: str | None = None, /, *, collection: str = "Harbor works", is_stale: bool = False,
         corrects: str | None = None, held: str | None = None, **args: Any) -> Case:
    args = {"collection": collection, "why": HARBOR_WHY, "changes": {}, **args}
    return Case(name, "edit_record", args, reason, row, is_stale, corrects, held)


def add(name: str, reason: str | None = None, /, *, collection: str = "Harbor works", held: str | None = None,
        **args: Any) -> Case:
    return Case(name, "add_record", {"collection": collection, "why": HARBOR_WHY, "item": {}, **args}, reason, held=held)


def plan(name: str, title: str, reason: str | None = None, /, *, collection: str = "Harbor plan", body: str | None = None,
         **item: Any) -> Case:
    args = {"collection": collection, "why": PLAN_WHY, "item": {"title": title, **item}, "body": body}
    return Case(name, "add_plan_item", {key: value for key, value in args.items() if value is not None}, reason)


def replan(name: str, row: str, reason: str | None = None, /, **args: Any) -> Case:
    return Case(name, "edit_plan_item", {"collection": "Harbor plan", "why": PLAN_WHY, **args}, reason, row)


def change(name: str, operation: str, reason: str | None = None, /, *, row: str | None = None, is_stale: bool = False,
           held: str | None = None, **args: Any) -> Case:
    """An operation of the write door. An ``item_key`` is given as the vessel, and gets the guards that ``args`` leaves out."""
    args = {"collection": "Harbor works", "why": HARBOR_WHY, **args}
    return Case(name, "change_records", {"operation": f"records.{operation}", "arguments": args}, reason, row, is_stale, held=held)


def tool(command: str) -> str:
    """The public tool that carries ``command``."""
    return public_surface.DOORS["write"] if command == "change_records" else command


#: What an item needs to be under way.
AGREED = {"commitment": "committed", "horizon": "quarter"}
UNDER_WAY = {"status": "active", **AGREED}

CASES = [
    add("one_field", item={"vessel": "Heron"}),
    add("every_type", collection=WORKS, item={
        "note": "Two lines\nand a \"quote\"", "vessel": "Étude", "built": "1998-05-04", "moored": "2026-01-02T03:04:05Z",
        "tons": 12.5, "crew": 3, "afloat": True, "rig": "sloop", "berths": ["south", "north"],
        "keeper": {"since": "2024-02-29", "name": "Ines"}}),
    add("other_spellings", item={
        "vessel": "Brent", "built": "2030-01-01", "moored": "2026-01-02T03:04:05.120+02:00", "tons": 7, "crew": -1,
        "afloat": False, "rig": "ketch", "berths": [], "note": ""}),
    add("held_formats", item={
        "vessel": "Curlew", "built": "1998-05-05", "moored": "2026-01-02T03:04:06.120+02:00", "rig": "sloop", "tons": 0.0}),
    add("null_value", item={"vessel": "Eider", "built": None, "rig": None}),
    add("body_and_date", item={"vessel": "Gannet", "crew": 4}, effective_at="2026-01-02",
        body="Seen from the pier.\r\n\n[[Dunlin]] e\u0301 `<b>`\n"),
    add("effective_instant", item={"vessel": "Heron II"}, effective_at="2026-01-02T03:04:05.120+02:00", body="", hold=False),
    add("random_key", collection=BOOK, item={"vessel": "Dunlin", "crew": 2}),
    add("random_key_again", collection="tide book", item={"vessel": "Dunlin", "crew": 2}),
    add("three_part_key", collection=BOOK, item={"crew": 2, "vessel": "Dunlin", "built": "1998-05-04"}),
    add("late_time", "args_unported", item={"vessel": "Ibis"}, effective_at="2999-01-01"),
    add("origin", "args_unported", item={"vessel": "Ibis"}, body="<!-- exomem-origin: {} -->"),
    add("same_key", "args_unported", item={"vessel": "Heron"}),
    add("unknown_column", "args_unported", item={"vessel": "Fulmar", "sails": 2}),
    add("no_key", "args_unported", item={"note": "No vessel is named."}),
    add("text_for_a_number", "args_unported", item={"vessel": "Fulmar", "crew": "3"}),
    add("unknown_collection", "name_unresolved", collection="Harbour works", item={"vessel": "Fulmar"}),
    add("no_link", collection=PILOTS, item={"pilot": "Ines"}),
    edit("change_one_field", "Heron", changes={"crew": 2}),
    edit("change_every_type", "Étude", collection=WORKS, changes={
        "note": "One line", "built": "1998-05-05", "moored": "2026-01-02T03:04:05.5+02:00", "tons": 13, "crew": None,
        "afloat": False, "rig": "ketch", "berths": ["north"], "keeper": {"name": "Ada"}}),
    edit("change_the_body", "Heron", "args_unported", changes={"crew": 3}, body="Seen again.\n"),
    edit("change_nothing", "Heron", changes={"crew": 2}, effective_at=TODAY),
    edit("new_key", "Brent", changes={"vessel": "Brent II"}),
    edit("a_row_of_an_older_release", "Skua", collection=BOOK, changes={"crew": 2}),
    edit("complete_key", "Dunlin", collection=BOOK, changes={"built": "1998-05-06"}),
    # The row says that its crew is 4 from 2 January on.
    edit("later", "Gannet", changes={"crew": 5}, effective_at="2026-02-01"),
    edit("between", "Gannet", changes={"crew": 3, "note": "Seen."}, effective_at="2026-01-15T10:00:00+02:00"),
    edit("same_then", "Gannet", changes={"crew": 4}, effective_at="2026-01-10"),
    edit("before_the_row", "Gannet", changes={"crew": 4, "tons": 2.0}, effective_at="2026-01-01"),
    # It moves the value of `between` to a later day.
    edit("a_correction", "Gannet", changes={"crew": 6}, corrects="between", effective_at="2026-01-25"),
    edit("after_a_correction", "Gannet", changes={"crew": 3}, effective_at="2026-01-16"),
    edit("before_the_correction", "Gannet", changes={"crew": 7}, effective_at="2026-01-14"),
    edit("null_in_the_past", "Gannet", changes={"crew": None}, effective_at="2026-01-20"),
    # The event has the points of a write by field, and a repair names the fields of the refused call before its own.
    edit("two_more_later", "Gannet", changes={"tons": 4.0, "afloat": True}, effective_at="2026-02-01"),
    edit("a_held_past", "Gannet", "args_unported", changes={"tons": 3.0, "crew": "many"}, effective_at="2026-01-18"),
    edit("its_repair_in_the_past", "Gannet", held="a_held_past", changes={"crew": 8, "afloat": False}, effective_at="2026-01-18"),
    edit("a_present_field", "Gannet", changes={"built": "1998-05-07"}, effective_at=TODAY),
    # The engine reads an object without the order of its names. A byte that keeps the caller's order shows here.
    add("names_in_another_case", effective_at="2026-01-02", item={
        "vessel": "Pintail", "note": "Small.", "Note": "Large.", "crew": 2,
        "keeper": {"zone": "south", "since": "2024-02-29", "Zone": "north", "name": "Ines",
                   "at": {"pier": 1, "Pier": 2, "\ufb01n": 3, "Étude": 4}}}),
    edit("names_changed_in_another_case", "Pintail", effective_at="2026-01-05", changes={
        "note": "Small again.", "keeper": {"zone": "north", "name": "Ines", "Zone": "south"}, "Note": "Large again."}),
    edit("names_of_the_past_in_another_case", "Pintail", effective_at="2026-01-03", changes={
        "note": "Then.", "crew": 1, "Note": "Then too."}),
    edit("names_corrected_in_another_case", "Pintail", corrects="names_changed_in_another_case", changes={"note": "A.", "Note": "B."}),
    add("held_names_in_another_case", "args_unported", item={"vessel": "Smew", "note": "Small.", "crew": "many", "Note": "Large."}),
    add("their_resumption", held="held_names_in_another_case", item={"note": "Smaller.", "crew": 4, "Note": "Larger."}),
    # A correction keeps the time or the values that it does not name.
    edit("a_corrected_value", "Gannet", changes={"crew": 2}, corrects="a_correction"),
    edit("a_correction_of_a_correction", "Gannet", changes={}, corrects="a_corrected_value", effective_at="2026-01-26"),
    edit("a_corrected_time", "Gannet", changes={}, corrects="two_more_later", effective_at="2026-02-03"),
    edit("a_corrected_present_value", "Gannet", changes={"built": "1998-05-08"}, corrects="a_present_field"),
    # The first save dates every field that it set, a present one and one of the past, and no field that it left out.
    edit("a_corrected_first_save", "Gannet", changes={}, corrects="body_and_date", effective_at="2026-01-03"),
    edit("a_value_corrected_before", "Gannet", "args_unported", changes={"crew": 1}, corrects="between"),
    edit("a_correction_of_nothing", "Gannet", "args_unported", changes={}, corrects="a_corrected_time"),
    edit("a_field_that_it_did_not_give", "Gannet", "args_unported", changes={"note": "Later."}, corrects="a_corrected_time"),
    edit("before_the_value_that_it_follows", "Gannet", "args_unported", changes={}, corrects="a_corrected_time",
         effective_at="2026-01-05"),
    edit("after_the_value_that_follows", "Gannet", "args_unported", changes={}, corrects="a_correction_of_a_correction",
         effective_at="2026-02-05"),
    edit("stale_id", "Heron", "args_unported", is_stale=True, changes={"crew": 5}),
    edit("taken_key", "Curlew", "args_unported", changes={"vessel": "Heron"}),
    edit("no_vessel", "Curlew", "args_unported", changes={"vessel": None}),
    edit("no_change", "Curlew", "args_unported"),
    edit("redraw", "Curlew", "args_unported", refresh_presentation=True),
    add("a_held_item", "args_unported", item={"vessel": "Merlin", "crew": "many", "tons": 3}, body="Seen once.\n"),
    add("its_resumption", held="a_held_item", item={"crew": 4}),
    edit("a_held_change", "Curlew", "args_unported", changes={"crew": "many", "tons": 3}),
    edit("its_repair", "Curlew", held="a_held_change", changes={"crew": 4}),
    add("a_row_to_take_back", effective_at="2026-01-05", body="Seen once.\n", item={
        "vessel": "Petrel", "built": "2001-05-04", "moored": "2026-01-02T03:04:05Z", "crew": 3, "rig": "sloop", "berths": ["south"]}),
    change("taken_back_by_an_old_id", "retract", "args_unported", row="Heron", is_stale=True),
    change("taken_back", "retract", row="Petrel"),
    add("back_before_its_values", "args_unported", item={"vessel": "Petrel", "crew": 4}, effective_at="2026-01-04"),
    # The fields that the row had, and that this call does not name, are gone from this time on.
    add("back_again", item={"vessel": "Petrel", "crew": 4, "tons": 2.5}, effective_at="2026-01-06"),
    edit("before_it_was_back", "Petrel", changes={"crew": 5}, effective_at="2026-01-05T12:00:00Z"),
    change("under_an_old_guard", "retract", "args_unported", item_key="Petrel", expected_container_hash="0" * 64),
    change("taken_back_by_its_key", "retract", item_key="Petrel"),
    add("a_held_return", "args_unported", item={"vessel": "Petrel", "crew": "many"}),
    add("its_return", held="a_held_return", item={"crew": 6}),
    change("taken_back_a_third_time", "retract", row="Petrel"),
    # Its values are the ones that it had, so the time that the call states dates nothing.
    add("back_as_it_was", item={"vessel": "Petrel", "crew": 6}, effective_at="2026-01-02"),
    add("a_wrong_row", "args_unported", item={"vessel": "Teal", "crew": "many"}),
    change("the_wrong_row_thrown_away", "discard", "args_unported", held="a_wrong_row"),
    # The value of the row stays, and Python alone writes a number of that size.
    add("a_large_number", "args_unported", item={"vessel": "Albatross", "tons": 1e22}, effective_at="2026-02-01"),
    edit("before_a_large_number", "Albatross", "args_unported", changes={"tons": 2.0}, effective_at="2026-01-20"),
    plan("an_idea", "Dredge the basin"),
    plan("an_outcome", "Open the west pier", kind="outcome", priority="high", window_start="2026-01-02",
         window_end="2026-03-31", **UNDER_WAY),
    plan("a_child", "Étude of the piles", kind="initiative", parent="@an_outcome", assignee="Ines", Assignee="Ola", put_off="2026-02-01",
         due="2026-01-20T10:00:00+02:00", body="Ask the divers.\n", **UNDER_WAY),
    plan("a_grandchild", "Count the piles", kind="work-item", parent="@a_child", status="waiting", **AGREED),
    plan("a_phase", "Phase one", kind="phase", parent="@an_outcome", **UNDER_WAY),
    plan("a_phase_below", "Phase two", kind="phase", parent="@a_phase", **UNDER_WAY),
    plan("in_a_small_plan", "Paint the rail", collection=SMALL, priority="low"),
    plan("no_title", "", "args_unported"),
    plan("same_title", "Dredge the basin", "args_unported"),
    plan("no_parent", "Survey the piles", "args_unported", kind="initiative", **UNDER_WAY),
    plan("wrong_parent", "Survey the piles", "args_unported", kind="work-item", parent="@an_outcome", **UNDER_WAY),
    plan("lost_parent", "Survey the piles", "args_unported", kind="initiative", parent=f"evermatter://plan/{WORK_ID}/{WORK_ID}"),
    plan("no_such_status", "Survey the piles", "args_unported", status="someday"),
    plan("not_agreed", "Survey the piles", "args_unported", status="active", horizon="week"),
    plan("ends_first", "Survey the piles", "args_unported", window_start="2026-01-03", window_end="2026-01-02"),
    plan("an_area", "Upkeep of the pier", "args_unported", kind="area"),
    plan("in_an_area", "Fix the crane", area="@an_area"),
    plan("in_no_area", "Survey the piles", "args_unported", area="@an_outcome"),
    plan("wrong_parent_in_this_vault", "Survey the piles", "args_unported", kind="phase", parent="@a_child"),
    plan("a_result", "Chart the piles", parent="@a_child", results=["[[Tide log]]"], **UNDER_WAY),
    replan("a_status", "Dredge the basin", status="waiting"),
    replan("other_values", "Étude of the piles", changes={
        "assignee": None, "Assignee": "Una", "put_off": "2026-02-15", "window_end": "2026-02-28", "priority": "critical"}),
    replan("another_title", "Dredge the basin", changes={"title": "Dredge the harbor basin", "health": "at-risk"}),
    replan("another_body", "Étude of the piles", body="Ask the divers again.\n"),
    replan("values_and_body", "Count the piles", changes={"due": "2026-02-03T00:00:00Z"}, body="Twelve so far."),
    replan("done_with_no_result", "Count the piles", status="completed"),
    # The plan holds this text already. No page has that title, and the reply says so again.
    replan("the_same_result", "Chart the piles", changes={"results": ["[[Tide log]]"], "health": "at-risk"}),
    replan("done_with_a_result", "Chart the piles", status="completed"),
    replan("done_as_the_vault_says", "Phase two", status="handed-over"),
    replan("laid_away", "Count the piles", changes={"lifecycle": "archived"}),
    replan("a_status_laid_away", "Count the piles", "args_unported", status="completed"),
    replan("the_same_status", "Dredge the harbor basin", "args_unported", status="waiting"),
    replan("the_same_values", "Étude of the piles", "args_unported", changes={"priority": "critical"}),
    replan("laid_away_above_others", "Open the west pier", "args_unported", changes={
        "status": "completed", "lifecycle": "archived"}),
    replan("a_circle", "Phase one", "args_unported", changes={"parent": "@a_phase_below"}),
    plan("an_aim", "Keep the pier open", kind="outcome"),
    plan("a_phase_of_it", "Phase three", kind="phase", parent="@an_aim"),
    # An initiative may stand alone, but this vault lets no phase lie under one.
    replan("a_kind_that_its_children_refuse", "Keep the pier open", "args_unported", changes={"kind": "initiative"}),
    replan("no_parent_left", "Étude of the piles", "args_unported", changes={"parent": None}),
    replan("no_status_left", "Étude of the piles", "args_unported", changes={"status": None}),
    replan("now_an_area", "Dredge the harbor basin", "args_unported", changes={"kind": "area"}),
    # A promise waits in the inbox without a parent. Once it leaves, the parents of its kind in this vault count.
    plan("a_promise_in_the_inbox", "Phase four", kind="phase", commitment="committed"),
    replan("a_promise_leaves_the_inbox_alone", "Phase four", "args_unported", changes={"status": "planned", "horizon": "quarter"}),
    replan("a_promise_leaves_the_inbox", "Phase four", changes={
        "status": "planned", "horizon": "quarter", "parent": "@a_phase"}),
]


@pytest.fixture(autouse=True)
def pages(vault_root, monkeypatch):  # noqa: F811
    """The pages that show a whole collection, which a new collection has."""
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})


def unknown_sources(*args: Any, plan: Any = version_sources.plan, **named: Any) -> Any:
    """Bind the sources of a save as an older release did, which did not say whether it knew them all."""
    bindings, known = plan(*args, **named)
    return bindings, [(ordinal, False, prior) for ordinal, _, prior in known]


@contextmanager
def documents(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make each collection as an older release did, which kept a row as one document. It stays so until it is converted."""
    with monkeypatch.context() as older:
        older.setattr(typed_storage, "migrate_batch", lambda *args, **named: "ready")
        yield


@pytest.fixture(params=[typed_storage.TYPED_V2, typed_storage.JSON_V1])
def served(request, vault_root, tmp_path, monkeypatch):  # noqa: F811
    async def prepare(server: Client) -> None:
        with documents(monkeypatch) if request.param == typed_storage.JSON_V1 else nullcontext():
            await collection(server, WORKS, VESSELS, [])
            await collection(server, PILOTS, LINKS, [])
            with monkeypatch.context() as older:
                older.setattr(version_sources, "plan", unknown_sources)
                await collection(server, BOOK, TIDES, [{"vessel": "Skua"}])
            await asyncio.to_thread(save, vault_root, "Knowledge Base/_Schema/planning-values.yaml", VALUES)
            await plans(server)
        with closing(sqlite3.connect(connection.store_path(vault_root))) as conn:
            assert conn.execute("SELECT DISTINCT encoding FROM collections").fetchall() == [(request.param,)]

    return captured(vault_root, tmp_path / "saves", monkeypatch, CASES, prepare)


def captured(
    vault_root: Path, held: Path, monkeypatch: pytest.MonkeyPatch, cases: list[Case],  # noqa: F811
    prepare: Callable[[Client], Awaitable[None]], ahead: Mapping[str, Callable[[], None]] | None = None,
) -> Path:
    """What Python did for each of the ``cases``, in the folder that it gives the engine, once ``prepare`` made the
    collections. ``ahead`` has what is done to the store before the case of that name."""
    held.mkdir()
    cases = deepcopy(cases)  # each call gets the ids of its own vault, and the next capture starts without them
    now: dict[str, Any] = {}
    publish, terminal = views.PublicationBatch.publish, writer_lease.committed_terminal

    store = connection.store_path(vault_root)

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            with closing(sqlite3.connect(held / name)) as copy:
                conn.backup(copy)

    def filed(name: str) -> None:
        with suppress(shutil.Error):  # A temporary file of the projector is gone before its turn.
            shutil.copytree(vault_root, held / f"{name}.files", dirs_exist_ok=True)

    def is_drained() -> bool:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            waiting = "SELECT EXISTS(SELECT 1 FROM store_projection_queue) OR EXISTS(SELECT 1 FROM store_derivation_queue)"
            return conn.execute(waiting).fetchone() == (0,)

    def is_published(kept_id: str) -> bool:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            page = "SELECT p.state FROM held_candidates h JOIN projection_state p ON p.path=h.view_path WHERE h.held_id=?"
            return conn.execute(page, (kept_id,)).fetchone() == ("current",)

    def saving(leaf: Any) -> Any:
        def held_open(self: Any, *args: Any, **named: Any) -> Any:
            # Its transaction has begun, so the projector of the views adds nothing before the save itself.
            # A call that goes back is asked on the store as it was before Python did anything for it.
            if now.get("is_equal"):
                now["thread"] = threading.get_ident()
                copied(f"{now['name']}.sqlite")
                filed(now["name"])
                now["queued"] = self.connection.execute(
                    "SELECT EXISTS(SELECT 1 FROM projection_state WHERE pending_sha256 IS NOT NULL)").fetchone()[0] == 1
            return leaf(self, *args, **named)
        return held_open

    def publishing(self: Any) -> Any:
        if now.get("thread") == threading.get_ident() and self.committed:
            del now["thread"]
            copied(f"{now['name']}.after")
        return publish(self)

    def answering(*args: Any, **named: Any) -> Any:
        made = terminal(*args, **named)
        if "name" in now:
            now["terminal"] = json.loads(json.dumps(made))
        return made

    monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
    monkeypatch.setattr(  # Each save asks it for the collection first.
        writer.CollectionWriter, "_identified_collection", saving(writer.CollectionWriter._identified_collection))  # noqa: SLF001
    refusal = writer.CollectionWriter._held  # noqa: SLF001
    # A discard asks for the refused row first, and no other save asks with ``corrections``.
    monkeypatch.setattr(writer.CollectionWriter, "_held", lambda self, *args, **named: (
        saving(refusal) if named.get("corrections") else refusal)(self, *args, **named))
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(server)
            # The projectors write the pages of the collections and the saved ones, and on a busy machine they come after the
            # first cases. The engine gives a save back that links to a page without its file.
            with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
                written = [vault_root / path for (path,) in conn.execute("SELECT manifest_path FROM collections")]
            await asyncio.to_thread(until, lambda: is_drained() and all(page.is_file() for page in written), 60)
            seen: dict[str, list[str]] = {}
            made: dict[str, dict[str, Any]] = {}
            refused: dict[str, str] = {}
            corrected = {case.corrects for case in cases}
            for case in cases:
                if ahead and case.name in ahead:
                    await asyncio.to_thread(ahead[case.name])
                args = case.args.get("arguments", case.args)
                if case.row is not None:
                    row = await row_id(server, args["collection"], case.row)
                    ids = seen.setdefault(case.row, [])
                    ids += [row] if row not in ids else []
                    names = {"edit_plan_item": "plan_item", "change_records": "item_id"}
                    args[names.get(case.tool, "record")] = ids[-2] if case.is_stale else row
                if "item_key" in args:
                    args.update({**guards(store, args["item_key"]), **args, "item_key": guards(store, args["item_key"])["item_key"]})
                values = case.args.get("item") or case.args.get("changes") or {}
                for name in ("parent", "area"):
                    if str(values.get(name)).startswith("@"):
                        above = made[values[name][1:]]
                        values[name] = f"evermatter://plan/{above['collection_id']}/{above['plan_id']}"
                if case.corrects is not None:
                    case.args["options"] = {"corrects": made[case.corrects]["timeline"]["transition_id"]}
                if case.held is not None:
                    (args["held"],) = [kept_id for kept_id, name in refused.items() if name == case.held]
                    if case.reason is None:
                        # A repair whose page the service has not published yet goes back to Python.
                        await asyncio.to_thread(until, partial(is_published, args["held"]), 60)
                copied(f"{case.name}.sqlite")
                if case.reason is not None:  # the others get theirs with the store, once the save has begun
                    filed(case.name)
                with capabilities.active_surface(PUBLIC):
                    state = await asyncio.to_thread(
                        save_state_records.state, vault_root, plans="plan_item" in case.tool, call=case.args)
                now.update(name=case.name, is_equal=case.reason is None)
                result = await server.call_tool(tool(case.tool), case.args, raise_on_error=False)
                now.pop("thread", None)
                # A case that Python refused although the engine is to save it proves nothing.
                assert case.reason is not None or "terminal" in now, (case.name, result.structured_content)
                with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
                    for (kept_id,) in conn.execute("SELECT held_id FROM held_candidates"):
                        refused.setdefault(kept_id, case.name)
                state["record"]["vault"] = str(held / f"{case.name}.files")
                kept = {**now, "tool": case.tool, "args": case.args, "state": state,
                        "reply": result.structured_content}
                now.clear()
                if "terminal" in kept:
                    made[case.name] = kept["terminal"]["leaf_result"]
                kept["given"] = _given(
                    held / f"{case.name}.after", kept.get("terminal"), args.get("held"))
                (held / f"{case.name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
                if case.name in corrected:
                    # The store keeps the second of a save. A value that another save followed in the same second can no longer
                    # be corrected, because its place in the timeline would be the later one's.
                    await asyncio.sleep(1.01 - time.time() % 1)

    asyncio.run(run())
    return held


async def row_id(server: Client, name: str, named: str) -> str:
    if name.endswith("plan"):
        tool, field, args = "query_plan_items", "title", {"options": {"lifecycle": "all"}}
    else:
        tool, field, args = "query_records", "vessel", {}
    # A reply holds only so many bytes of rows, so it is asked for no other field.
    asked = {"collection": name, "columns": [field], "limit": 100, **args}
    return [row["id"] for row in (await call(server, tool, asked))["rows"] if row[field] == named][0]


def guards(store: Path, vessel: str) -> dict[str, str]:
    """The key of a present vessel, and what a call that names it by this key says of the state that it saw."""
    with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
        collection_id, generation, head, key, version, payload = conn.execute(
            "SELECT c.collection_id,c.generation,c.audit_head,i.item_key,i.row_version,i.payload_hash FROM items i "
            "JOIN collections c USING (collection_id) WHERE c.collection_id=? AND instr(i.natural_key,?)", (CID, vessel)).fetchone()
    return {"item_key": key, "expected_container_hash": tokens.container_hash(collection_id, generation, head),
            "expected_item_version": tokens.item_version(collection_id, key, version, payload)}


async def plans(server: Client) -> None:
    for path, manifest in ((WORK, PLAN), (SMALL, SMALL_PLAN)):
        await call(server, "plan_memory", {
            "action": "create", "manifest_path": path, "manifest_text": manifest, "why": PLAN_WHY})


def _given(after: Path, terminal: dict[str, Any] | None, held: str | None) -> dict[str, Any]:
    """The clock and the ids of the save, read from its rows, so that the engine draws the same."""
    given = {"release": __version__, "audience": "owner", "surface": "mcp", "receipt_id": None, "idempotency_key": None,
             "request_id": "00000000-0000-4000-8000-0000000000aa", "ids": [f"{number:08x}" * 4 for number in range(1, 9)],
             "at_ns": 1_800_000_000 * 10**9, "day": "2027-01-15"}
    if terminal is None or not after.exists():
        return given
    with closing(sqlite3.connect(after)) as conn:
        conn.row_factory = sqlite3.Row
        retired = [json.loads(install)["token"] for (install,) in conn.execute(
            "SELECT install_json FROM projection_state WHERE kind='held' AND path LIKE '%/'||?||'.md'", (held,))]
        if terminal["leaf_result"]["operation"] == "discard":
            return given  # the chain says nothing of it, so no row has its time
        txn = conn.execute("SELECT * FROM txns ORDER BY commit_seq DESC LIMIT 1").fetchone()
        (key,) = conn.execute(
            "SELECT iif(i.natural_key IS NULL AND e.effect='insert',i.item_key,NULL) FROM audit_effects e JOIN item_rows i USING(row_id) "
            "WHERE e.txn_id=?", (txn["txn_id"],)).fetchone()
    drawn = [*([] if key is None else [key.replace("-", "")]), f"{txn['transition_id']}{0:08x}", *retired]
    at = dt.datetime.fromisoformat(txn["committed_at"])
    return {**given, "request_id": terminal["request_id"], "receipt_id": terminal["receipt_id"],
            "at_ns": int(at.timestamp()) * 10**9, "day": at.date().isoformat(), "ids": drawn}


def tables(path: Path) -> dict[str, list[str]]:
    """Every row of every table, as text that keeps a value's type."""
    with closing(sqlite3.connect(path)) as conn:
        names = [name for (name,) in conn.execute("SELECT name FROM sqlite_schema WHERE type='table' ORDER BY name")]
        return {name: sorted(repr(row) for row in conn.execute(f'SELECT * FROM "{name}"')) for name in names}  # noqa: S608


def difference(theirs: Path, ours: Path) -> str:
    left, right = tables(theirs), tables(ours)
    lines = []
    for name in sorted({*left, *right}):
        changed = list(difflib.unified_diff(left.get(name, []), right.get(name, []), "python", "engine", n=0, lineterm=""))
        lines += [f"{name}: {line}" for line in changed if line[:3] not in ("---", "+++", "@@ ")]
    return "\n".join(lines)


def _queued(capture: Path) -> bool:
    return json.loads(capture.read_text(encoding="utf-8")).get("queued", False)


def compared(kept: dict[str, Any], case: Case, held: Path) -> str:
    """What the engine did otherwise than Python in this case, or nothing."""
    made = json.loads((held / f"{case.name}.made").read_text(encoding="utf-8"))
    if case.reason is not None or "refused" in made:
        return "" if made == {"refused": case.reason} else f"asked for {case.reason}: {json.dumps(made)[:300]}"
    *advice, saved = made["intents"]
    # Python gives no advice about a row that is taken back.
    is_advised = kept["terminal"]["leaf_result"]["operation"] != "retract"
    assert advice == [{"advice_skipped": ["related_pages", "due_state", "recurrence"]}] * is_advised
    assert saved["row_saved"].endswith("/_collection.md")
    python, ours = kept["terminal"], made["terminal"]
    assert ours.pop("_worker_advice_unavailable", None) == ("advice_skipped" if is_advised else None)
    # The advice that the engine names as left out.
    leaf = python["leaf_result"]
    if "warnings" in leaf:
        leaf["warnings"] = [each for each in leaf["warnings"] if not each.startswith("RELATED_PAGES")]
        python["warnings_count"] = len(leaf["warnings"])
    lines = [difference(held / f"{case.name}.after", held / f"{case.name}.sqlite")]
    if json.dumps(python) != json.dumps(ours):
        lines += [f"python: {json.dumps(python)}", f"engine: {json.dumps(ours)}"]
    with closing(sqlite3.connect(held / f"{case.name}.sqlite")) as conn:
        conn.row_factory = sqlite3.Row
        # Each reads the whole chain, from its first row.
        chain.verify_store_chain(conn)
        history.verify(conn, leaf["collection_id"])
        lines += _index_faults(conn, leaf["collection_id"])
    return "\n".join(line for line in lines if line)


def _index_faults(conn: sqlite3.Connection, collection_id: str) -> list[str]:
    """What Python's own functions find wrong with the indexes over the rows that the engine wrote."""
    native_operands.register_native_operands(conn, databases={native_operands.FileRole.STORE: "main"})
    (table,) = [name for (name,) in conn.execute("SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE 'cq~_%' ESCAPE '~'")
                if collection_id.replace("-", "") in name]
    return [message for (message,) in conn.execute(f'PRAGMA integrity_check("{table}")') if message != "ok"]


def _again(served: Path, name: str, of: str, **said: Any) -> dict[str, Any]:
    """The call `of` once more, as the case `name`."""
    kept = {**json.loads((served / f"{of}.json").read_text(encoding="utf-8")), **said}
    kept["state"]["record"]["vault"] = str(served / f"{name}.files")
    shutil.copytree(served / f"{of}.files", served / f"{name}.files")
    shutil.copyfile(served / f"{of}.sqlite", served / f"{name}.sqlite")
    (served / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
    return kept


#: What another writer changes between the decision of a save and its turn. Each takes away one thing that the save rests on.
OVERTAKEN = {
    "generation": "UPDATE collections SET generation=generation+1",
    "manifest": "UPDATE collections SET manifest_version=manifest_version+1",
    "history": "UPDATE collections SET audit_head='another'",
    # Python alone carries totals and the times of a field on with each row, and a new layout until it is ready.
    "totals": "INSERT INTO rollup_definitions(collection_id,name,state,definition_json) "
              "SELECT collection_id,'Totals','building','{}' FROM collections",
    "times": "INSERT INTO field_span_state(collection_id,field_path,encoding_hash,built_through,ready) "
             "SELECT collection_id,'crew','',0,0 FROM collections",
    "next_encoding": "INSERT INTO typed_encoding_mappings(collection_id,generation,state,layout_json,layout_hash) "
                     "SELECT c.collection_id,coalesce(max(m.generation),0)+1,'building',coalesce(m.layout_json,'{}'),"
                     "coalesce(m.layout_hash,'') FROM collections c LEFT JOIN typed_encoding_mappings m "
                     "ON m.collection_id=c.collection_id GROUP BY c.collection_id",
    "next_table": "INSERT INTO query_projection_mappings(collection_id,generation,state,plan_json,plan_hash) "
                  "SELECT collection_id,generation+1,'building',plan_json,plan_hash FROM query_projection_mappings",
    # The save would go on in the table and in the encoding that readers have left.
    "other_table": "UPDATE query_projection_mappings SET generation=generation+1",
}
LEFT = {
    typed_storage.TYPED_V2: "UPDATE typed_encoding_mappings SET state='retired' WHERE state='ready'",
    typed_storage.JSON_V1: f"UPDATE collections SET encoding='{typed_storage.TYPED_V2}'",
}
#: What the schema of the store has when a collection of this encoding has an index.
KEYS = {typed_storage.TYPED_V2: f"{native_operands.FUNCTION}(", typed_storage.JSON_V1: "json_extract(keys_json,"}


def test_a_save_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a wrong byte in any row that a save writes, a row that it leaves out, a chain that Python cannot follow,
    and a call that the engine would commit although Python refuses it or stores something else for it. Catches a save
    over a change that came in between, and one that throws away what somebody wrote in the page of a refused row."""
    with closing(sqlite3.connect(served / "one_field.sqlite")) as conn:
        ((encoding,),) = conn.execute("SELECT DISTINCT encoding FROM collections")
    overtaken = {**OVERTAKEN, "left_encoding": LEFT[encoding]}
    for name, change in overtaken.items():
        _again(served, f"overtaken_{name}", "change_one_field", between=change)
    kept = _again(served, "written_in", "its_resumption")
    (page,) = (served / "written_in.files").rglob(f"{kept['args']['held']}.md")
    page.write_bytes(page.read_bytes() + b"I asked Ines.\n")
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    for name, reason in (("written_in", "collection_shape"), *((f"overtaken_{name}", "conflict") for name in overtaken)):
        assert json.loads((served / f"{name}.made").read_text(encoding="utf-8")) == {"refused": reason}, name
    with closing(sqlite3.connect(served / "one_field.sqlite")) as conn:
        kept_by = [sql for (sql,) in conn.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")]
    # Without an index over the engine's functions, or over the keys that it writes for a document, they would not be tested.
    assert any(KEYS[encoding] in sql for sql in kept_by)
    # The page that Python published for the last save is still queued by its digest when the next save comes.
    assert any(_queued(served / f"{case.name}.json") for case in CASES if case.reason is None)
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)


@pytest.fixture
def store(vault_root):  # noqa: F811
    """The vault's own store, for the grant of `test_save_protocol`."""
    path = connection.store_path(vault_root)

    def named() -> dict[str, Any]:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            return pinned(path, views.store_identity(conn))
    return path, named


def stated(vault_root, command: str) -> dict[str, Any]:  # noqa: F811
    """What the worker states of the vault with this save."""
    with capabilities.active_surface(PUBLIC):
        return save_state_records.state(vault_root, plans="plan_item" in command)


def asked(
    vault_root, client, store, command: str, args: dict[str, Any], *, given: save_protocol.Given | None = None,  # noqa: F811
    confirm: Callable[[int], str | None] = lambda _fencing_token: "g", state: dict[str, Any] | None = None,
) -> save_protocol.SaveReply:
    """Ask the engine for a save under the policy `g`."""
    with request_scope(owner_principal(surface="mcp")):
        return client.save(
            command, args, token=save_protocol.new_token(), budget_ms=5000, store=store[1](), write_root=vault_root,
            state=state or stated(vault_root, command), confirm=confirm,
            principal=read_engine_client.principal_frame(vault_root, owner_principal(surface="mcp")),
            given=given or save_protocol.Given.here(request_id=str(uuid.uuid4()), receipt_id=None), digests={"governance": "g"})


def test_a_save_lands_only_where_the_worker_confirms_it_inside_the_transaction(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a save beside a machine that took the lease over, one under a policy that changed since the frame, and an
    engine that is of no use after a question that nobody answered in time."""
    (tmp_path / "journal").mkdir()
    told: list[int] = []

    def taken(_fencing_token: int) -> str:
        raise RuntimeError("another machine has the lease")

    def slow(_fencing_token: int) -> str:
        time.sleep(0.9)
        return "g"

    def held(fencing_token: int) -> str:
        with closing(sqlite3.connect(store[0], timeout=0)) as conn, pytest.raises(sqlite3.OperationalError, match="locked"):
            conn.execute("BEGIN IMMEDIATE")
        told.append(fencing_token)
        return "g"

    async def made() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])

    def kept() -> list[Any]:
        with closing(sqlite3.connect(store[0])) as conn:
            return conn.execute("SELECT max(txn_id), (SELECT count(*) FROM store_meta) FROM txns").fetchall()

    asyncio.run(made())
    before = kept()
    row = {"collection": "Harbor works", "why": HARBOR_WHY, "item": {"vessel": "Brent"}}
    for confirm, reason in ((taken, "no_lease"), (lambda _token: "h", "conflict"), (slow, "deadline")):
        assert grant() is None
        reply = asked(vault_root, client, store, "add_record", row, confirm=confirm)
        assert (reply.status, reply.reason) == (save_protocol.REFUSED, reason)
        assert kept() == before, reason
    assert grant() is None
    assert asked(vault_root, client, store, "add_record", row, confirm=held).status == save_protocol.SAVED
    assert told == [1]


#: The transaction that the store has just taken in, and a hash that nobody computed.
NEW, WRONG = "(SELECT max(txn_id) FROM txns)", f"'{'0' * 64}'"
THE_VERSION = f"(row_id,row_version)=(SELECT row_id,version_after FROM audit_effects WHERE txn_id={NEW})"
#: One wrong row for each thing that the engine rebuilds from the store before it commits.
FAULTS = {
    "event": ("txns", "why='Another reason.'", f"txn_id={NEW}"),
    "link": ("txns", f"event_hash={WRONG}", f"txn_id={NEW}-1"),
    "version": ("versions", "body='Another text.'", THE_VERSION),
    "row": ("item_rows", f"payload_hash={WRONG}", f"updated_txn={NEW}"),
    "head": ("store_meta", f"value={WRONG}", "key='store_head_hash'"),
    # The heads are right, and only the transaction's own hash is not, or the number of the transactions.
    "own_hash": ("txns", f"event_hash={WRONG}", f"txn_id={NEW}"),
    "count": ("store_meta", "value='1'", "key='commit_seq'"),
    "collection": ("collections", f"audit_head={WRONG}", f"updated_txn={NEW}"),
    "effect": ("audit_effects", f"hash_before={WRONG}", f"txn_id={NEW}"),
    "point": ("timeline_points", "value_json='9'", f"txn_id={NEW}"),
    "point_of_another_version": ("timeline_points", "row_version=row_version-1", f"txn_id={NEW}"),
    "stated_time": ("version_effective", "effective_at='2026-01-03'", THE_VERSION),
    "no_mark_of_a_time": ("txns", "timeline_version=NULL", f"txn_id={NEW}"),
}
#: The same for a row that is taken back, which has no version of its own.
FAULTS_OF_A_RETRACTION = {
    **{name: FAULTS[name] for name in ("event", "link", "head", "own_hash", "count", "collection", "effect")},
    "kept_key": ("item_rows", "natural_key='Heron'", f"retracted_txn={NEW}"),
    "still_there": ("item_rows", "retracted_txn=NULL", f"retracted_txn={NEW}"),
    "another_version": ("item_rows", "row_version=row_version+1", f"retracted_txn={NEW}"),
}


@contextmanager
def wrong(path: Path, fault: tuple[str, str, str]) -> Iterator[None]:
    """Let the store change one row of each save after its transaction has its place in the chain, as a writer with this
    fault would leave it."""
    table, change, where = fault
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        (versions,) = [name for (name,) in conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE 'tv~_%' ESCAPE '~'")]
        table = versions if table == "versions" else table
        conn.execute(f"DROP TRIGGER IF EXISTS {table}_append_only_update")
        conn.execute("CREATE TRIGGER fault AFTER INSERT ON store_meta WHEN NEW.key='store_head_hash' "
                     f"BEGIN UPDATE {table} SET {change} WHERE {where}; END")  # noqa: S608
        # A change that names no column of the store would fail each save too, and prove nothing.
        conn.execute("EXPLAIN INSERT INTO store_meta VALUES ('store_head_hash', '')")
        try:
            yield
        finally:
            conn.execute("DROP TRIGGER fault")


@pytest.mark.parametrize("command", ["edit_record", "change_records"])
def test_a_save_that_stored_a_wrong_row_leaves_nothing(vault_root, store, client, grant, tmp_path, command):  # noqa: F811
    """Catches a check that passes a row which Python's verifier refuses for ever, and one that moves the collection's
    mark or leaves a row of the save although it refuses."""
    (tmp_path / "journal").mkdir()

    async def made() -> str:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            return await row_id(server, "Harbor works", "Heron")

    def saved() -> save_protocol.SaveReply:
        """An edit, which has a version before it, of a time in the past, which has a point. Or the row taken back."""
        assert grant() is None
        call = {"collection": "Harbor works", "why": HARBOR_WHY}
        return asked(vault_root, client, store, command, {
            "edit_record": {**call, "record": row, "changes": {"crew": 2}, "effective_at": "2026-01-02"},
            "change_records": {"operation": "records.retract", "arguments": {**call, "item_id": row}},
        }[command])

    row = asyncio.run(made())
    for what, fault in (FAULTS if command == "edit_record" else FAULTS_OF_A_RETRACTION).items():
        with wrong(store[0], fault):
            before = tables(store[0])
            reply = saved()
            assert (reply.status, reply.reason) == (save_protocol.REFUSED, "store_error"), what
            # Every table, so the mark of the collection too.
            assert tables(store[0]) == before, what
    assert saved().status == save_protocol.SAVED
    with closing(sqlite3.connect(store[0])) as conn:
        # Without a point and a time, four of the faults of an edit change nothing.
        assert command != "edit_record" or conn.execute(f"SELECT count(*) FROM timeline_points JOIN version_effective USING (row_id,row_version) "  # noqa: S608
                            f"WHERE txn_id={NEW}").fetchone() == (1,)


#: How a field names rows of the register of pilots, and the register of vessels with each kind of such a field.
NAMES_A_PILOT = f"{{type: string, references: {{collection: {LINKED}}}}}"
MANNED = VESSELS.replace("  natural_key: [vessel]\n  fields:\n", f"""  natural_key: [vessel]
  fields:
    master: {NAMES_A_PILOT}
    mates: {{type: array, items: {{type: string}}, references: {{collection: {LINKED}}}}}
    watches: {{type: array, items: {{type: object, properties: {{pilot: {NAMES_A_PILOT}}}}}}}
""")


@contextmanager
def referring(path: Path, field: str, option: dict[str, Any]) -> Iterator[None]:
    """Let the stored header of the register have this option in the references of the field. Python's parser refuses an
    option that it does not know, so no tool makes such a header."""
    stored = "SELECT manifest_text,schema_json FROM collection_manifests WHERE collection_id=?"
    guard = "SELECT name,sql FROM sqlite_schema WHERE type='trigger' AND name='collection_manifests_append_only_update'"

    def write(text: str, schema: str) -> None:
        with closing(sqlite3.connect(path, isolation_level=None)) as conn:
            ((name, trigger),) = conn.execute(guard)
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(f"DROP TRIGGER {name}")
            assert conn.execute("UPDATE collection_manifests SET manifest_text=?,schema_json=? WHERE collection_id=?",
                                (text, schema, CID)).rowcount == 1
            conn.execute(trigger)
            conn.execute("COMMIT")

    with closing(sqlite3.connect(path)) as conn:
        ((text, schema),) = conn.execute(stored, (CID,))
    changed = json.loads(schema)
    spec = changed["fields"][field]
    while not spec.get("references"):
        spec = spec["items"] if spec.get("items") else spec["properties"]["pilot"]
    spec["references"].update(option)
    (line,) = [line for line in text.splitlines() if line.startswith(f"    {field}: ")]
    options = "".join(f", {name}: {json.dumps(value)}" for name, value in option.items())
    write(text.replace(line, line.replace(LINKED, LINKED + options)), json.dumps(changed))
    try:
        yield
    finally:
        write(text, schema)


def test_an_unknown_option_of_a_reference_hands_back_every_save(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a save that leaves out a rule of the owner: an option inside `references` that this engine does not know
    may forbid the save of a row that names nobody, and the taking back of one."""
    (tmp_path / "journal").mkdir()

    async def made() -> list[str]:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, PILOTS, LINKS, [])
            await collection(server, WORKS, MANNED, [{"vessel": "Heron", "crew": 1}, {"vessel": "Osprey", "crew": 1}])
            return [await row_id(server, "Harbor works", vessel) for vessel in ("Heron", "Osprey")]

    heron, osprey = asyncio.run(made())
    call_of = {"collection": "Harbor works", "why": HARBOR_WHY}
    calls = {
        "add_record": {**call_of, "item": {"vessel": "Brent", "crew": 2}},
        "edit_record": {**call_of, "record": heron, "changes": {"crew": 3}},
        "change_records": {"operation": "records.retract", "arguments": {**call_of, "item_id": osprey}},
    }
    states = {command: stated(vault_root, command) for command in calls}

    def saved(command: str) -> tuple[str, str | None]:
        assert grant() is None
        reply = asked(vault_root, client, store, command, calls[command], state=states[command])
        return reply.status, reply.reason

    for field, option in (("master", {"on_retract": "refuse"}), ("master", {"unique": True}),
                          ("mates", {"on_retract": "refuse"}), ("watches", {"unique": True})):
        with referring(store[0], field, option):
            before = tables(store[0])
            for command in calls:
                assert saved(command) == (save_protocol.REFUSED, "collection_shape"), (field, option, command)
            assert tables(store[0]) == before, (field, option)
    # An option that the engine does know, put into the header in the same way, stops none of them.
    with referring(store[0], "master", {"key": {"pilot": "master"}}):
        for command in calls:
            assert saved(command)[0] == save_protocol.SAVED, command


def test_a_sound_call_that_the_engine_does_not_carry_out_is_pythons(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a sound call that the engine calls malformed, and one of which it saves only the part that it knows."""
    (tmp_path / "journal").mkdir()

    async def made() -> str:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            return await row_id(server, "Harbor works", "Heron")

    heron = asyncio.run(made())
    call_of = {"collection": "Harbor works", "why": HARBOR_WHY}
    for command, args in (
        ("add_record", {**call_of, "item": {"vessel": "Brent"}, "options": {"unheard": None}}),
        ("edit_record", {**call_of, "record": heron, "changes": {"crew": 3}, "options": {"unheard": None}}),
        ("change_records", {"operation": "records.retract", "arguments": {**call_of, "item_key": heron}}),
    ):
        assert grant() is None
        before = tables(store[0])
        reply = asked(vault_root, client, store, command, args)
        assert (reply.status, reply.reason, reply.field) == (save_protocol.REFUSED, "args_unported", None), command
        assert tables(store[0]) == before, command


def test_a_plan_item_is_not_judged_by_a_registry_that_changed_since_the_state(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a plan item that the engine stores by the values of a registry that another writer has replaced."""
    (tmp_path / "journal").mkdir()
    item = {"collection": "Harbor plan", "why": PLAN_WHY, "item": {"title": "Dredge the basin"}}

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await plans(server)
            assert await asyncio.to_thread(grant) is None
            ask = partial(asyncio.to_thread, asked, vault_root, client, store, "add_plan_item", item)
            older, other = [await asyncio.to_thread(stated, vault_root, "add_plan_item") for _ in range(2)]
            # A Python whose tables this engine does not have would compose the text that a hash covers in its own way.
            other["record"]["unicode"] = "13.0.0"
            reply = await ask(state=other)
            assert (reply.status, reply.reason) == (save_protocol.REFUSED, "registry_skew")
            await asyncio.to_thread(save, vault_root, "Knowledge Base/_Schema/planning-values.yaml", VALUES)
            reply = await ask(state=older)
            assert (reply.status, reply.reason) == (save_protocol.REFUSED, "registry_skew")
            assert (await ask()).status == save_protocol.SAVED

    asyncio.run(run())


def test_python_goes_on_from_a_row_that_the_engine_saved(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a save that the core's own transaction does not hold, and a row or a chain that Python's next save, on a
    connection that has seen the store before, cannot go on from."""
    def saved(command: str, name: str, args: dict[str, Any]) -> None:
        reply = asked(vault_root, client, store, command, {"collection": name, "why": HARBOR_WHY, **args})
        assert reply.status == save_protocol.SAVED, reply
        assert reply.terminal["leaf_result"]["outcome"] == "committed"

    (tmp_path / "journal").mkdir()

    async def by_turns(server: Client, tool: str, name: str, row: str, changes: list[dict[str, Any]]) -> None:
        """Python makes the first change, the engine the next, and so on."""
        for at, change in enumerate(changes):
            args = {"plan_item" if tool == "edit_plan_item" else "record": await row_id(server, name, row), **change}
            if at % 2:
                await asyncio.to_thread(saved, tool, name, args)
            else:
                await call(server, tool, {"collection": name, "why": HARBOR_WHY, **args})

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            await plans(server)
            assert await asyncio.to_thread(grant) is None
            await asyncio.to_thread(saved, "add_record", "Harbor works", {"item": {"vessel": "Brent", "crew": 2}})
            await by_turns(server, "edit_record", "Harbor works", "Brent", [{"changes": {"crew": crew}} for crew in (3, 4, 5, 6)])
            rows = (await call(server, "query_records", {"collection": "Harbor works"}))["rows"]
            assert {row["vessel"]: row["crew"] for row in rows} == {"Heron": 1, "Brent": 6}

            await asyncio.to_thread(saved, "add_plan_item", "Harbor plan", {"item": {"title": "Dredge the basin", "due": "2026-01-20T10:00:00Z"}})
            await by_turns(server, "edit_plan_item", "Harbor plan", "Dredge the basin", [
                {"status": "waiting"}, {"status": "cancelled"}, {"changes": {"priority": "low"}}, {"changes": {"priority": "high"}}])
            (item,) = (await call(server, "query_plan_items", {"collection": "Harbor plan"}))["rows"]
            assert (item["status"], item["priority"]) == ("cancelled", "high")

    asyncio.run(run())


@pytest.mark.parametrize("command", ["add_record", "edit_record", "change_records", "add_plan_item", "edit_plan_item"])
def test_a_readable_collection_can_refuse_a_write(vault_root, store, client, grant, tmp_path, command):  # noqa: F811
    """A read releases the manifest and the row. The same owner must still get Python's refusal on a write."""
    from evermatter import access

    (tmp_path / "journal").mkdir()

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            await plans(server)
            await call(server, "add_plan_item", plan("first", "Dredge the basin").args)
            row = await row_id(server, "Harbor works", "Heron")
            item = await row_id(server, "Harbor plan", "Dredge the basin")
            args = {
                "add_record": add("more", item={"vessel": "Brent"}).args,
                "edit_record": edit("more", "Heron", record=row, changes={"crew": 2}).args,
                "change_records": change("less", "retract", item_id=row).args,
                "add_plan_item": plan("more", "Repair the pier").args,
                "edit_plan_item": replan("later", "Dredge the basin", plan_item=item, status="waiting").args,
            }[command]
            rules = access.access_config_path(vault_root)
            rules.write_text("readonly: [Records, Planning]\n", encoding="utf-8")
            refused = await server.call_tool(tool(command), args, raise_on_error=False)
            assert "COLLECTION_NOT_FOUND" in str(refused.structured_content), refused
            assert await asyncio.to_thread(grant) is None
            before = await asyncio.to_thread(asked, vault_root, client, store, command, args)
            assert (before.status, before.reason) == (save_protocol.REFUSED, "governance"), before
            rules.unlink()
            assert await asyncio.to_thread(grant) is None
            after = await asyncio.to_thread(asked, vault_root, client, store, command, args)
            assert after.status == save_protocol.SAVED, after

    asyncio.run(run())


def test_a_capture_folder_gives_the_row_back_to_python(vault_root, store, client, grant, tmp_path, monkeypatch):  # noqa: F811
    """A read releases this collection in full. Only Python can check the proposed membership of its new row."""
    from evermatter.governance import connector_boundary

    (tmp_path / "journal").mkdir()

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, VESSELS, [{"vessel": "Heron", "crew": 1}])
            boundary = connector_boundary.Snapshot("held", frozenset(), (), (RECORDS,))
            monkeypatch.setattr(connector_boundary, "snapshot", lambda *_a, **_kw: boundary)
            args = add("more", item={"vessel": "Brent"}).args
            assert await asyncio.to_thread(grant) is None
            reply = await asyncio.to_thread(asked, vault_root, client, store, "add_record", args)
            assert (reply.status, reply.reason) == (save_protocol.REFUSED, "governance"), reply
            await call(server, "add_record", args)
            assert await row_id(server, "Harbor works", "Brent")

    asyncio.run(run())
