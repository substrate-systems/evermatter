"""The engine keeps the totals and the time index of a collection as Python does, with each row that it saves.

Each group of calls below goes to a Python server, and the engine saves each call again on a copy of the store as that
call found it (`test_record_saves.py`). Every table must then be equal. Python also builds the totals and the index of
the store that the engine left again, from nothing, and must come to the same rows.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_totals.py``. It takes the
binary that `test_record_saves.py` takes.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PUBLIC, call, collection
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import (
    DRIVER,
    PLAN,
    PLAN_WHY,
    PLANNING,
    RECORDS,
    UNDER_WAY,
    WORK,
    WORK_ID,
    Case,
    _given,
    add,
    compared,
    difference,
    edit,
    pages,  # noqa: F401
    plan,
    replan,
    row_id,
    tables,
    tool,
)
from test_record_saves import change as door

from evermatter import capabilities, context_refs, memory_refs, save_state_records, writer_lease
from evermatter import server as server_module
from evermatter.collection_store import (
    connection,
    index_migrations,
    rollups,
    timeline_index,
    views,
    writer,
)

pytestmark = pytest.mark.timeout(900)

LEDGER, LEDGER_ID = f"{RECORDS}/Quay ledger/_collection.md", "00000000-0000-4000-8000-0000000000d0"
EVERY = "[count, min, max, latest]"
#: A total for each reduction over each type, in days and in weeks, by no group, by one and by two. One gives its fields
#: out of their alphabetical order, one needs no rows beside its state, and one keeps nothing but the number of rows.
MANIFEST = f"""---
type: collection
exomem_id: {LEDGER_ID}
title: Quay ledger
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
rollups:
  by_day:
    bucket: day
    timestamp: day
    values:
      tons: [count, sum, avg, min, max, latest]
      crew: [count, sum, avg, min, max, latest]
      afloat: [count, latest]
      rig: {EVERY}
      grade: {EVERY}
      home: {EVERY}
      note: {EVERY}
      seen: {EVERY}
  by_week: {{bucket: week, timestamp: day, group_by: [rig], values: {{tons: [sum], crew: [avg]}}}}
  local_day: {{bucket: day, timestamp: at, group_by: [grade, berth], values: {{crew: [min], day: [max], at: [latest]}}}}
  local_week: {{bucket: week, timestamp: at, values: {{tons: [sum, max]}}}}
  seen_day: {{bucket: day, timestamp: seen, group_by: [tons], values: {{note: [min, max], berth: [latest], crew: [min]}}}}
  seen_week: {{bucket: week, timestamp: seen, group_by: [afloat, note], values: {{tons: [latest]}}}}
  rows_alone: {{bucket: week, timestamp: day, group_by: [berth]}}
item_schema:
  natural_key: [vessel]
  fields:
    vessel: {{type: string, required: true}}
    day: {{type: date}}
    at: {{type: datetime, offset: zone}}
    zone: {{type: string}}
    seen: {{type: datetime}}
    tons: {{type: number}}
    crew: {{type: integer}}
    afloat: {{type: boolean}}
    rig: {{type: enum, enum: [sloop, ketch, "\u00c9toile"]}}
    grade: {{type: enum, enum: [1, 2.5, -3, 0.1, true, "x"]}}
    home: {{type: link}}
    berth: {{type: string}}
    note: {{type: string}}
    berths: {{type: array, items: {{type: string}}}}
---
"""
#: The fields that a time index may be over.
SCALARS = ["vessel", "day", "at", "zone", "seen", "tons", "crew", "afloat", "rig", "grade", "home", "berth", "note"]
PLANS = PLAN.replace("item_schema:", """rollups:
  due_weeks: {bucket: week, timestamp: due, group_by: [status], values: {priority: [count, latest], title: [min, max]}}
item_schema:""")
#: Two pages by their stored references. Python resolves neither, and gives no warning about them.
LAMP, OTHER_LAMP = (context_refs.stored(memory_refs.memory_ref(f"00000000-0000-4000-8000-0000000000{end}")) for end in ("e1", "e2"))


class Group(NamedTuple):
    """The calls that one server gets, on rows that Python has already."""

    cases: list[Case]
    rows: list[dict[str, Any]] = []
    #: The fields with a time index.
    indexed: list[str] = SCALARS
    #: How many of the rows the build of the totals and of the index has passed, or None for one that has ended.
    built: int | None = None


def ledger(name: str, reason: str | None = None, /, effective_at: str | None = None, **item: Any) -> Case:
    """A new row, whose key is the name of the case."""
    more = {} if effective_at is None else {"effective_at": effective_at}
    return add(name, reason, collection="Quay ledger", item={"vessel": name, **item}, **more)


def change(name: str, row: str, reason: str | None = None, /, effective_at: str | None = None, **changes: Any) -> Case:
    more = {} if effective_at is None else {"effective_at": effective_at}
    return edit(name, row, reason, collection="Quay ledger", changes=changes, **more)


def taken(name: str, row: str) -> Case:
    """The row leaves the ledger."""
    return door(name, "retract", collection="Quay ledger", row=row)


def returned(name: str, row: str, /, effective_at: str | None = None, **item: Any) -> Case:
    """A new row of a vessel that was taken back."""
    more = {} if effective_at is None else {"effective_at": effective_at}
    return add(name, collection="Quay ledger", item={"vessel": row, **item}, **more)


MONDAY, SUNDAY, LONG = "2026-03-02", "2026-03-08", "z" * 400
TOTALS = Group([
    ledger("heron", day=MONDAY, tons=0.1, crew=3, afloat=True, rig="sloop", grade=1, note="b", seen="2026-03-02T10:00:00Z"),
    ledger("brent", day=MONDAY, tons=0.2, crew=5, afloat=False, rig="ketch", grade=True, note="\u00e9 \"q\" \\ \U0001f30a",
           seen="2026-03-02T23:30:00-02:00"),
    ledger("no_time", tons=4, crew=1),
    ledger("null_time", day=None, at=None, seen=None, tons=4.0),
    ledger("same_place", day=MONDAY, tons=0.1, crew=3, afloat=None, rig="\u00c9toile", grade=2.5, note=None),
    ledger("sunday", day=SUNDAY, tons=1, crew=0, grade=-3, note="a", berths=["south"]),
    # An engine stores no such number, but goes on from the sum that has it. Python reads it before a long text only.
    ledger("huge", "args_unported", day=MONDAY, tons=1e300, crew=9007199254740993, zone=LONG),
    ledger("beyond_a_double", "args_unported", day=MONDAY, tons=-1e16, grade=0.1),
    ledger("tiny", "args_unported", day=MONDAY, tons=1e-05),
    ledger("round", day=MONDAY, tons=100000.0, crew=-7, grade="x"),
    # The bucket is read again, with the rows that only Python stores.
    change("least_leaves", "beyond_a_double", "args_unported", day=SUNDAY),
    change("least_goes_up", "round", crew=6, tons=0.3),
    change("greatest_goes", "huge", tons=None),
    change("latest_leaves", "same_place", day=SUNDAY),
    change("to_a_null", "heron", tons=None, note=None),
    change("from_a_null", "heron", tons=0.1, note="c"),
    change("another_type", "sunday", tons=1.0),
    change("a_zero", "sunday", tons=0.0),
    change("a_zero_below", "sunday", tons=-0.0),
    change("the_same", "sunday", tons=-0.0, crew=0),
    change("loses_its_time", "brent", day=None),
    change("has_none_again", "no_time", crew=2),
    change("gets_a_time", "no_time", day="2026-03-04"),
    change("back_again", "brent", day=MONDAY),
    change("text_that_says_no_day", "null_time", day="20260302"),
    # The declared field says where an instant was.
    ledger("waits_for_a_zone", at="2026-03-02T23:30:00Z", crew=2, tons=3),
    ledger("east", at="2026-03-01T23:30:00Z", zone="+02:00", crew=4, berth="south", tons=2.5),
    ledger("own_zone", at="2026-03-01T23:30:00-05:00", crew=4, grade=1),
    ledger("zone_wins", at="2026-03-01T23:30:00-05:00", zone="+01:00", crew=1, grade=1, berth=None),
    ledger("same_zone", at="2026-03-08T23:30:00+01:00", zone="+01:00", crew=8, grade=True, berth=None),
    ledger("zone_is_no_zone", at="2026-03-01T23:30:00-05:00", zone="Z", crew=1),
    ledger("zone_unknown", at="2026-03-01T23:30:00-05:00", zone="-00:00", crew=1),
    ledger("own_zone_unknown", at="2026-03-01T23:30:00-00:00", seen="2026-03-01T23:30:00-00:00", crew=1),
    ledger("before_the_epoch", at="1969-12-31T23:59:59.999999Z", zone="-00:01", seen="1969-12-31T23:59:59.5Z", day="1969-12-31", tons=5),
    change("a_zone_comes", "waits_for_a_zone", zone="+05:30"),
    change("a_zone_goes", "east", zone=None),
    change("another_zone", "zone_wins", zone="-11:00"),
    change("the_zone_that_it_had", "own_zone", zone="-05:00"),
    # The last row leaves its bucket, and its group.
    change("leaves_nothing", "before_the_epoch", day="1970-01-01", seen="2026-03-02T00:00:00Z"),
    ledger("one", seen="2026-03-03T10:00:00Z", tons=1, note="n", crew=1),
    ledger("one_and_no_more", seen="2026-03-03T10:00:00Z", tons=1.0, note="n", crew=1),
    ledger("no_tons", seen="2026-03-03T10:00:00Z", tons=None, crew=1),
    ledger("tons_missing", seen="2026-03-03T10:00:00Z", crew=1, afloat=True),
    ledger("a_long_number", seen="2026-03-03T10:00:00Z", tons=123456789012345.6, crew=9007199254740993),
    change("a_number_as_long", "tons_missing", crew=9007199254740992),
    # The link and the totals over it are read, though this engine stores no new link.
    ledger("linked", "collection_shape", day=MONDAY, home=LAMP),
    change("a_link_stays", "linked", tons=2),
    change("a_link_moves", "linked", day=SUNDAY),
], indexed=[])

SPANS = Group([
    ledger("heron", crew=2, tons=1, day=MONDAY, seen="2026-03-02T10:00:00Z", afloat=True, rig="sloop", grade=1, note="a"),
    change("another_value", "heron", crew=3, tons=1.0, afloat=False, grade=True),
    change("comes_back", "heron", crew=2, tons=1, grade=2.5),
    change("no_value_changes", "heron", crew=2),
    change("a_null", "heron", crew=None, note=None),
    change("in_the_past", "heron", effective_at="2026-01-05", crew=7, zone="+01:00"),
    change("between_two", "heron", effective_at="2026-01-10T08:00:00.25+02:00", crew=8, note="b"),
    change("the_same_as_then", "heron", effective_at="2026-01-07", crew=7),
    change("joins_two", "heron", effective_at="2026-01-12", crew=2),
    ledger("dated", effective_at="2026-02-01", crew=1, rig="ketch", day="2026-03-02"),
    change("on_that_day", "dated", effective_at="2026-02-01", crew=4),
    change("later", "dated", effective_at="2026-02-03", crew=5, rig="\u00c9toile"),
    change("before_it", "dated", effective_at="2026-01-20", crew=None, day=SUNDAY),
    edit("a_correction", "dated", collection="Quay ledger", changes={"crew": 6}, corrects="later"),
    edit("a_corrected_time", "dated", collection="Quay ledger", corrects="a_correction", effective_at="2026-02-04"),
    change("after_a_correction", "dated", crew=9),
    ledger("linked", "collection_shape", home=LAMP, crew=1),
    change("another_link", "linked", "collection_shape", home=OTHER_LAMP),
    # It moves the link to a time before the row was written, so the first link comes back after it.
    change("a_link_in_the_past", "linked", effective_at="2026-01-05", home=OTHER_LAMP),
    change("a_link_once_more", "linked", effective_at="2026-01-06", home=OTHER_LAMP),
    change("beside_a_link", "linked", crew=2),
    ledger("text_day", "args_unported", day="2026-W10-1", crew=1, tons=1e300, zone=LONG),
    change("text_day_goes", "text_day", tons=1),
])

_HERON = {"day": MONDAY, "tons": 0.1, "crew": 3, "afloat": True, "rig": "sloop", "grade": 1, "note": "a", "seen": "2026-03-02T10:00:00Z"}
#: A row takes what it brought with it, and one that comes back brings what it says now, with the times of its whole history.
TAKEN = Group([
    ledger("heron", **_HERON),
    ledger("brent", day=MONDAY, tons=0.2, crew=5, rig="ketch", grade=2.5, note="c", at="2026-03-02T10:00:00Z"),
    ledger("gannet", day=MONDAY, tons=0.15, crew=4, note="b", berth="south"),
    ledger("no_time", tons=4, crew=1),
    ledger("dated", effective_at="2026-02-01", crew=1, day=SUNDAY),
    ledger("linked", "collection_shape", day=MONDAY, home=LAMP),
    change("another_link", "linked", "collection_shape", home=OTHER_LAMP),
    change("a_second_value", "brent", crew=7, note=None),
    taken("the_greatest", "brent"),
    taken("the_least", "heron"),
    taken("a_link", "linked"),
    taken("the_last_of_its_day", "gannet"),
    taken("one_without_a_time", "no_time"),
    returned("with_other_values", "brent", day=MONDAY, tons=0.3, crew=6),
    returned("as_it_was", "heron", **_HERON),
    returned("without_a_time", "gannet", tons=1),
    returned("with_a_time", "no_time", day=SUNDAY, tons=4, crew=1),
    change("changed_after_it_came_back", "brent", crew=8, day=SUNDAY),
    taken("a_second_time", "heron"),
    returned("a_second_return", "heron", day=SUNDAY, note="a"),
    taken("one_with_a_time_of_its_own", "dated"),
    returned("from_a_day_on", "dated", effective_at="2026-02-03", crew=2, day=MONDAY),
    change("a_value_from_before", "dated", effective_at="2026-01-20", crew=5),
    edit("a_correction_of_its_first_save", "dated", collection="Quay ledger", changes={"crew": 4}, corrects="dated"),
])

#: The build has passed the first two rows. It comes to the third later, and the saves must leave that row to it.
BUILDING = Group([
    change("a_built_row", "first", crew=5, day=SUNDAY),
    change("a_built_row_without_a_day", "second", crew=6, day=None),
    change("a_row_ahead", "third", crew=7, day=SUNDAY),
    ledger("a_new_row", crew=8, day=MONDAY),
    taken("a_built_row_taken", "first"),
    taken("a_row_ahead_taken", "third"),
    returned("a_built_row_back", "first", crew=1, day=MONDAY),
    returned("a_row_ahead_back", "third", crew=2, day=MONDAY),
], [{"vessel": name, "crew": at, "day": MONDAY} for at, name in enumerate(("first", "second", "third"), 1)], ["crew", "day"], 2)

PLANNED = Group([
    plan("dredge", "Dredge the basin", due="2026-01-20T10:00:00+02:00", priority="low"),
    plan("paint", "Paint the pier", due="2026-01-21T10:00:00Z", priority="high", kind="outcome", **UNDER_WAY),
    plan("no_due_day", "Count the piles"),
    replan("another_status", "Dredge the basin", status="waiting"),
    replan("another_week", "Paint the pier", changes={"due": "2026-02-20T10:00:00Z"}),
    replan("a_field_goes", "Dredge the basin", changes={"priority": "none"}),
    replan("due_no_more", "Paint the pier", changes={"due": None}),
], indexed=["status", "due", "priority", "title"])


def drawn(seed: int, saves: int) -> Group:
    """Rows and changes as chance gives them, each of values that the engine stores."""
    draw = random.Random(seed)  # noqa: S311
    instants = [f"2026-03-{day:02}T{hour:02}:15:00{zone}" for day in (1, 2, 8, 9) for hour in (0, 23)
                for zone in ("Z", "+13:00", "-11:30", "-00:00")]
    values: dict[str, list[Any]] = {
        "day": [MONDAY, "2026-03-03", SUNDAY, None], "at": [*instants, None], "seen": [*instants, None],
        "zone": ["+02:00", "-05:00", "-00:00", "Z", "somewhere", None],
        "tons": [0.1, 0.2, 0.3, 1, 1.0, 0.0, -0.0, -12.5, 100000.0, 0.0001, 99999999999999.9, 7, None],
        "crew": [0, 1, 2, -3, 9007199254740993, None], "afloat": [True, False, None], "rig": ["sloop", "ketch", "\u00c9toile", None],
        "grade": [1, 2.5, -3, 0.1, True, "x", None], "berth": ["south", "\u00e9", None], "note": ["a", "b", "B", "\U0001f30a", None],
    }
    cases, rows, gone = [], [], []
    for number in range(saves):
        given = {name: draw.choice(values[name]) for name in values if draw.random() < 0.4}
        time = draw.choice([None, None, "2026-01-05", "2026-01-06", "2026-01-06T10:00:00Z"])
        if len(rows) < 4 or draw.random() < 0.25:
            rows.append(f"row_{number}")
            cases.append(ledger(rows[-1], effective_at=time, **given))
        elif gone and draw.random() < 0.3:
            rows.append(gone.pop(draw.randrange(len(gone))))
            # It says no time: Python refuses one that lies before a value which the row had.
            cases.append(returned(f"return_{number}", rows[-1], **given))
        elif draw.random() < 0.15:
            gone.append(rows.pop(draw.randrange(len(rows))))
            cases.append(taken(f"taken_{number}", gone[-1]))
        else:
            cases.append(change(f"change_{number}", draw.choice(rows), effective_at=time, **(given or {"crew": 1})))
    return Group(cases)


GROUPS = {"totals": TOTALS, "spans": SPANS, "taken": TAKEN, "building": BUILDING, "planned": PLANNED, "drawn": drawn(1, 70)}


def types(conn: sqlite3.Connection, collection_id: str) -> Any:
    """The part of a manifest that the time index reads."""
    (schema,) = conn.execute("SELECT m.schema_json FROM collection_manifests m JOIN collections c USING (collection_id,manifest_version) "
                             "WHERE collection_id=?", (collection_id,)).fetchone()
    fields = {name: SimpleNamespace(type=spec["type"]) for name, spec in json.loads(schema)["fields"].items()}
    return SimpleNamespace(collection_id=collection_id, schema=SimpleNamespace(fields=fields))


def accounted(conn: sqlite3.Connection) -> Any:
    def execute(statement: str, given: Any = (), *, many: bool = False) -> Any:
        return conn.executemany(statement, given) if many else conn.execute(statement, given)

    return index_migrations.AccountedWriter(conn, execute)


def built_again(conn: sqlite3.Connection, collection_id: str, *, rows: int | None = None) -> None:
    """Let Python build the totals and the time index from the rows alone, or from the first ``rows`` of them."""
    ids = "(SELECT rollup_id FROM rollup_definitions WHERE collection_id=?)"
    for table in ("rollup_members", "rollup_buckets"):
        conn.execute(f"DELETE FROM {table} WHERE rollup_id IN {ids}", (collection_id,))  # noqa: S608
    conn.execute("UPDATE rollup_definitions SET state='building',last_row_id=0,flagged=0 WHERE collection_id=?", (collection_id,))
    keys = "(SELECT field_key FROM field_span_state WHERE collection_id=?)"
    conn.execute(f"DELETE FROM field_spans WHERE field_key IN {keys}", (collection_id,))  # noqa: S608
    conn.execute("UPDATE field_span_state SET built_through=0,ready=0 WHERE collection_id=?", (collection_id,))
    indexes = conn.execute("SELECT count(*) FROM field_span_state WHERE collection_id=?", (collection_id,)).fetchone()[0]
    while not rollups.backfill_batch(conn, collection_id, limit=rows or 500) and rows is None:
        pass
    for _ in range(indexes):
        assert timeline_index.backfill(accounted(conn), types(conn, collection_id), limit=rows or 500) is (rows is None)
        if rows is not None:
            # The next one is the index with the least rows, so each gets one batch.
            continue


@pytest.fixture(params=GROUPS)
def served(request, vault_root, tmp_path, monkeypatch):  # noqa: F811
    """What Python did for each case of a group, in the folder that it gives the engine (`test_record_saves.served`)."""
    group = GROUPS[request.param]
    held = tmp_path / "saves"
    held.mkdir()
    now: dict[str, Any] = {}
    publish, terminal, due = views.PublicationBatch.publish, writer_lease.committed_terminal, index_migrations.backfill_due
    store = connection.store_path(vault_root)
    is_planned = request.param == "planned"

    def waiting(conn: Any) -> Any:
        """The builds go on only as far as the test takes them."""
        return tuple((cid, projection, False, references, False, dates)
                     for cid, projection, _, references, _, dates in due(conn) if projection or references or dates)

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn, closing(sqlite3.connect(held / name)) as copy:
            conn.backup(copy)

    def saving(leaf: Any) -> Any:
        def held_open(self: Any, *args: Any, **named: Any) -> Any:
            if now.get("is_equal"):
                now["thread"] = threading.get_ident()
                copied(f"{now['name']}.sqlite")
                for folder in (RECORDS, PLANNING):
                    if (vault_root / folder).exists():
                        shutil.copytree(vault_root / folder, held / f"{now['name']}.files" / folder, dirs_exist_ok=True)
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

    monkeypatch.setattr(index_migrations, "backfill_due", waiting)
    monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
    monkeypatch.setattr(  # Each save asks it for the collection first.
        writer.CollectionWriter, "_identified_collection", saving(writer.CollectionWriter._identified_collection))  # noqa: SLF001
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    def prepare() -> None:
        """Give each field its index, as a query over its times does."""
        collection_id = WORK_ID if is_planned else LEDGER_ID
        with closing(sqlite3.connect(store, isolation_level=None, timeout=60)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for field in group.indexed:
                timeline_index.seed(accounted(conn), types(conn, collection_id), field, past_limit=True)
            built_again(conn, collection_id, rows=group.built)
            conn.execute("COMMIT")

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            if is_planned:
                await call(server, "plan_memory", {
                    "action": "create", "manifest_path": WORK, "manifest_text": PLANS, "why": PLAN_WHY})
            else:
                await collection(server, LEDGER, MANIFEST, group.rows)
            await asyncio.to_thread(prepare)
            made: dict[str, dict[str, Any]] = {}
            for case in group.cases:
                if case.row is not None:
                    field = {"edit_plan_item": "plan_item", "change_records": "item_id"}.get(case.tool, "record")
                    case.args.get("arguments", case.args)[field] = await row_id(server, "Harbor plan" if is_planned else "Quay ledger", case.row)
                if case.corrects is not None:
                    case.args["options"] = {"corrects": made[case.corrects]["timeline"]["transition_id"]}
                copied(f"{case.name}.sqlite")
                with capabilities.active_surface(PUBLIC):
                    state = await asyncio.to_thread(save_state_records.state, vault_root, plans="plan_item" in case.tool)
                now.update(name=case.name, is_equal=case.reason is None)
                result = await server.call_tool(tool(case.tool), case.args, raise_on_error=False)
                now.pop("thread", None)
                # Each case that the engine gives back is one that Python saves, but for the case that says so.
                assert "terminal" in now or case.name == "text_that_says_no_day", (case.name, result.structured_content, result.content)
                state["record"]["vault"] = str(held / f"{case.name}.files")
                kept = {**now, "tool": case.tool, "args": case.args, "state": state, "reply": result.structured_content}
                now.clear()
                if "terminal" in kept:
                    made[case.name] = kept["terminal"]["leaf_result"]
                kept["given"] = _given(held / f"{case.name}.after", kept.get("terminal"), None)
                (held / f"{case.name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")

    asyncio.run(run())
    return request.param, group, held


#: What another writer leaves, before the decision of a save or after it, and the answer of the engine. The totals and the
#: index of these are forms that Python alone goes on from.
OTHERS = {
    "next_form": ("UPDATE rollup_definitions SET definition_json=replace(definition_json,'\"version\":1','\"version\":2')",
                  "collection_shape", "conflict"),
    "unknown_bucket": ("UPDATE rollup_definitions SET definition_json=replace(definition_json,'\"day\",\"group','\"month\",\"group')",
                       "collection_shape", "collection_shape"),
    "other_hash": (f"UPDATE field_span_state SET encoding_hash='{timeline_index.encoding_hash('string')}' WHERE field_path='crew'",
                   "conflict", "conflict"),
}
#: The index of a field that the manifest does not declare. Python drops it with the save.
GONE = ("INSERT INTO field_span_state(field_key,collection_id,field_path,encoding_hash,built_through,ready) "
        f"VALUES (900,'{LEDGER_ID}','sails','',0,1),(901,'{LEDGER_ID}','berths','',0,1); "
        "INSERT INTO field_spans(field_key,value_tag,value_key,start_at,start_seq,row_id) VALUES (900,0,'',1,1,1),(901,0,'',1,1,1)")


def again(held: Path, name: str, of: str, *, before: str = "", between: str | None = None) -> None:
    """The call ``of`` once more as ``name``, on a store that another writer changed."""
    kept = {**json.loads((held / f"{of}.json").read_text(encoding="utf-8")), **({"between": between} if between else {})}
    kept["state"]["record"]["vault"] = str(held / f"{name}.files")
    shutil.copytree(held / f"{of}.files", held / f"{name}.files")
    shutil.copyfile(held / f"{of}.sqlite", held / f"{name}.sqlite")
    with closing(sqlite3.connect(held / f"{name}.sqlite")) as conn:
        conn.executescript(before)
    (held / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")


def rebuilt(path: Path) -> list[str]:
    """What Python's own build finds otherwise than the engine left it."""
    left = {name: rows for name, rows in tables(path).items() if name in ("rollup_buckets", "rollup_members", "field_spans")}
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn, closing(sqlite3.connect(":memory:")) as copy:
        conn.backup(copy)
        flagged = "SELECT rollup_id,flagged FROM rollup_definitions ORDER BY rollup_id"
        counted = copy.execute(flagged).fetchall()
        for (collection_id,) in copy.execute("SELECT DISTINCT collection_id FROM rollup_definitions").fetchall():
            built_again(copy, collection_id)
        faults = [] if copy.execute(flagged).fetchall() == counted else [f"flagged: {counted}"]
        for name, rows in left.items():
            found = sorted(repr(row) for row in copy.execute(f"SELECT * FROM {name}"))  # noqa: S608
            faults += [f"{name}: {row}" for row in {*found} ^ {*rows}]
    return faults


def covered(held: Path, cases: Iterable[Case]) -> set[str]:
    """Which of the changes that these tests are for the engine's saves made."""
    seen = set()
    for case in cases:
        if case.reason is not None:
            continue
        with closing(sqlite3.connect(held / f"{case.name}.sqlite")) as conn:
            rows = [json.loads(state)["fields"] for (state,) in conn.execute("SELECT state_json FROM rollup_buckets")]
            seen |= {"wide sum" for fields in rows for field in fields if abs(field[3]) > 2**1100}
            seen |= {"huge sum" for fields in rows for field in fields if abs(field[3]) > 2**2000}
            seen |= {"extreme" for fields in rows for field in fields if field[5] is not None}
            seen |= {"flagged" for _ in conn.execute("SELECT 1 FROM rollup_definitions WHERE flagged>0 LIMIT 1")}
            seen |= {"prior" for _ in conn.execute("SELECT 1 FROM field_spans WHERE prior_start_at IS NOT NULL LIMIT 1")}
            seen |= {"ended" for _ in conn.execute("SELECT 1 FROM field_spans WHERE end_at IS NOT NULL LIMIT 1")}
            seen |= {"unready" for _ in conn.execute("SELECT 1 FROM field_span_state WHERE ready=0 LIMIT 1")}
    return seen


#: What a group must reach, or its equal rows would prove nothing.
REACHED = {
    "totals": {"wide sum", "huge sum", "extreme", "flagged"}, "spans": {"prior", "ended", "flagged"},
    "taken": {"prior", "ended", "flagged", "extreme"},
    "building": {"unready", "flagged"}, "planned": {"extreme", "ended", "flagged"}, "drawn": {"extreme", "flagged", "ended"},
}


def test_a_save_keeps_the_totals_and_the_times_that_python_keeps(served, binary):  # noqa: F811
    """Catches a sum that is rounded or a digit off, a least, greatest or latest value that left its bucket and is still
    named, a row in the bucket of another day or group, one that left the collection and still counts, a total that a
    build would count twice, and a time index that answers with a value which the row did not have then. Each stays wrong
    in the store for ever, for no reader of it looks at the rows."""
    name, group, held = served
    first = next(case for case in group.cases if case.reason is None and case.row is not None)
    if name == "spans":
        for what, (change_of_another, *_) in OTHERS.items():
            again(held, f"before_{what}", first.name, before=change_of_another)
            again(held, f"between_{what}", first.name, between=change_of_another)
        again(held, "gone", first.name, before=GONE)
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(held)})  # noqa: S603

    found = {}
    for case in group.cases:
        found[case.name] = compared(json.loads((held / f"{case.name}.json").read_text(encoding="utf-8")), case, held)
        if case.reason is None and group.built is None:
            found[case.name] += "\n".join(rebuilt(held / f"{case.name}.sqlite"))
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    saved = [case for case in group.cases if "terminal" in json.loads((held / f"{case.name}.made").read_text(encoding="utf-8"))]
    assert len(saved) == sum(case.reason is None for case in group.cases) > 0
    assert REACHED[name] <= covered(held, group.cases)
    if name == "spans":
        for what, (_, *reasons) in OTHERS.items():
            for when, reason in zip(("before", "between"), reasons, strict=True):
                made = json.loads((held / f"{when}_{what}.made").read_text(encoding="utf-8"))
                assert made == {"refused": reason}, (when, what)
        assert difference(held / f"{first.name}.after", held / "gone.sqlite") == ""
