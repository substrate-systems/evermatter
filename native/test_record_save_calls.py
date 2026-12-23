"""Rows of records and plan items that the engine saves, compared with Python call by call: the rules that no other test
asks for, and calls drawn from a seed.

Each call goes to the public tool of a Python server. The store is copied as the call's transaction finds it and as it
leaves it; the engine then saves the same call on the first copy with Python's own clock and ids
(`src/record/proof.rs`), and every row of every table and the stored answer are compared. A call that Python refuses
must be refused by the engine too. Where the engine saved, Python builds the date index anew from the rows.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_save_calls.py``. The generator
takes more from ``SAVE_SEEDS`` (``first:last``) and ``SAVE_CALLS``.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import random
import shutil
import sqlite3
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from _public_call import public_call
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PUBLIC, call
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_saves import DRIVER, _given, _index_faults, difference

from evermatter import capabilities, init, page_ids, save_state_records, writer_lease
from evermatter import server as server_module
from evermatter import structured_collections as collections
from evermatter.collection_store import (
    capability,
    chain,
    connection,
    date_index,
    history,
    tokens,
    views,
    writer,
)

pytestmark = pytest.mark.timeout(900)

WHY = "An invented reason."
HEAD = """---
type: collection
exomem_id: {id}
title: {title}
semantic_profile: {profile}
collection_version: 1
schema_version: {version}
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
{more}item_schema:
  natural_key: [{key}]
  fields:
{fields}---
"""


def manifest(number: int, title: str, fields: dict[str, str], *, key: str = "title", more: str = "", plan: bool = False,
             version: int = 1) -> str:
    return HEAD.format(
        id=f"00000000-0000-4000-8000-0000000002{number:02x}", title=title, profile="planning" if plan else "records",
        version=version, more=more, key=key, fields="".join(f"    {name}: {spec}\n" for name, spec in fields.items()))


#: What every plan has, and no more.
CORE = {"title": "{type: string, required: true}", **dict.fromkeys(
    ["kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent"], "{type: string}")}


class Asked(NamedTuple):
    """One call and what each side made of it."""

    tool: str
    args: dict[str, Any]
    #: What the caller of Python's tool got.
    reply: Any
    is_saved: bool
    #: The engine's answer: `refused`, or what it saved.
    made: dict[str, Any]
    #: How the engine's save differs from Python's.
    wrong: str


class Both:
    """A Python server on a new vault, and the copies of its store on which the engine saves the same calls."""

    def __init__(self, root: Path, held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.held, self.server = root, held, None
        self.records = "Knowledge Base/Records" if (root / "Knowledge Base").exists() else "Records"
        self.plans = self.records.replace("Records", "Planning")
        self.calls: list[tuple[str, str, dict[str, Any], Any]] = []
        self._now: dict[str, Any] = {}
        now, publish, terminal = self._now, views.PublicationBatch.publish, writer_lease.committed_terminal
        leaf = writer.CollectionWriter._identified_collection  # noqa: SLF001

        def begun(writing: Any, *args: Any, **named: Any) -> Any:
            # The last time that a save asks for its collection is inside its transaction, where no projector comes between.
            if "name" in now:
                now["thread"] = threading.get_ident()
                self.copy(f"{now['name']}.sqlite")
                self.copy_pages(now["name"])
            return leaf(writing, *args, **named)

        def publishing(batch: Any) -> Any:
            if now.get("thread") == threading.get_ident() and batch.committed:
                now["thread"] = None
                self.copy(f"{now['name']}.after")
            return publish(batch)

        def answering(*args: Any, **named: Any) -> Any:
            made = terminal(*args, **named)
            if "name" in now:
                now["terminal"] = json.loads(json.dumps(made))
            return made

        monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
        monkeypatch.setattr(writer.CollectionWriter, "_identified_collection", begun)
        monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    def copy(self, name: str) -> None:
        with contextlib.closing(self.store()) as conn, contextlib.closing(sqlite3.connect(self.held / name)) as copy:
            conn.backup(copy)

    def copy_pages(self, name: str) -> None:
        """Keep the pages of the collections too: a save looks at the ones that the projector has just written."""
        for folder in (self.records, self.plans):
            if (self.root / folder).exists():
                kept = self.held / f"{name}.files" / folder
                shutil.rmtree(kept, ignore_errors=True)
                # A temporary file of the projector may be gone before its turn to be copied.
                with contextlib.suppress(shutil.Error):
                    shutil.copytree(self.root / folder, kept)

    def store(self) -> sqlite3.Connection:
        return sqlite3.connect(f"{connection.store_path(self.root).as_uri()}?mode=ro", uri=True)

    def rows(self, query: str, *args: Any) -> list[Any]:
        with contextlib.closing(self.store()) as conn:
            return conn.execute(query, args).fetchall()

    async def create(self, title: str, text: str, *, plan: bool = False) -> None:
        await call(self.server, "plan_memory" if plan else "record_memory", {
            "action": "create", "manifest_path": f"{self.plans if plan else self.records}/{title}/_collection.md",
            "manifest_text": text, "why": WHY})

    def id_of(self, key: str) -> str:
        """The id by which a caller names the row, at the version that it has now."""
        ((collection, version, payload),) = self.rows(
            "SELECT collection_id,row_version,payload_hash FROM item_rows WHERE item_key=?", key)
        return page_ids.part_id(key, tokens.item_version(collection, key, version, payload))

    async def ask(self, tool: str, args: dict[str, Any]) -> str | None:
        """Give Python the call and keep it for the engine. The key of the row that Python wrote."""
        name = f"{len(self.calls):04}"
        self.copy(f"{name}.sqlite")
        with capabilities.active_surface(PUBLIC):
            state = await asyncio.to_thread(save_state_records.state, self.root, plans="plan_item" in tool)
        self.copy_pages(name)
        state["record"]["vault"] = str(self.held / f"{name}.files")
        self._now.update(name=name)
        # A client gives JSON, in which a number has the type that its text says.
        result = await self.server.call_tool(tool, args, raise_on_error=False)
        now = dict(self._now)
        self._now.clear()
        after, made = self.held / f"{name}.after", now.get("terminal")
        is_saved = made is not None and after.exists() and made["leaf_result"]["outcome"] == "committed"
        given = _given(after, made, args.get("held")) if is_saved else {
            **_given(after, None, None), "at_ns": time.time_ns(), "day": dt.datetime.now(dt.UTC).date().isoformat()}
        (self.held / f"{name}.json").write_text(json.dumps({
            "tool": tool, "args": args, "state": state, "given": given}, ensure_ascii=False), encoding="utf-8")
        self.calls.append((tool, name, args, (result.structured_content, made if is_saved else None)))
        return made["leaf_result"].get("item_key", made["leaf_result"].get("plan_id")) if is_saved else None

    async def refused(self) -> str:
        """The refused row that Python kept last, once its page is written."""
        for _ in range(600):
            found = self.rows(
                "SELECT h.held_id,p.state FROM held_candidates h JOIN projection_state p ON p.path=h.view_path "
                "ORDER BY h.rowid DESC LIMIT 1")
            if found and found[0][1] == "current":
                return found[0][0]
            await asyncio.sleep(0.05)
        raise AssertionError("the page of a refused row was never written")

    def answers(self, driver: str, *, is_built: bool = True) -> list[Asked]:
        """Let the engine save each call, and compare. ``is_built``: the date index is ready, so it can be built anew."""
        asked = [driver, "--exact", DRIVER, "--ignored", "--nocapture"]
        subprocess.run(asked, check=True, capture_output=True,  # noqa: S603
                       env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(self.held)})
        found = []
        for tool, name, args, (reply, terminal) in self.calls:
            made = json.loads((self.held / f"{name}.made").read_text(encoding="utf-8"))
            if "refused" in made:
                wrong = ""
            elif terminal is None:
                wrong = f"Python refused what the engine saved: {json.dumps(reply)[:600]}"
            else:
                wrong = self._difference(name, terminal, made["terminal"], is_built)
            found.append(Asked(tool, args, reply, terminal is not None, made, wrong))
        return found

    def _difference(self, name: str, python: dict[str, Any], ours: dict[str, Any], is_built: bool) -> str:
        theirs, engine = self.held / f"{name}.after", self.held / f"{name}.sqlite"
        lines = [difference(theirs, engine)]
        ours.pop("_worker_advice_unavailable")
        leaf = python["leaf_result"]
        leaf["warnings"] = [each for each in leaf["warnings"] if not each.startswith("RELATED_PAGES")]
        python["warnings_count"] = len(leaf["warnings"])
        if json.dumps(python) != json.dumps(ours):
            lines += [f"python: {json.dumps(python)}", f"engine: {json.dumps(ours)}"]
        with contextlib.closing(sqlite3.connect(engine)) as conn:
            conn.row_factory = sqlite3.Row
            chain.verify_store_chain(conn)
            history.verify(conn, leaf["collection_id"])
            lines += _index_faults(conn, leaf["collection_id"])
            lines += self._dates_built_anew(conn, leaf["collection_id"]) if is_built else []
        return "\n".join(line for line in lines if line)

    def _dates_built_anew(self, conn: sqlite3.Connection, collection_id: str) -> list[str]:
        """How the date index differs from the one that Python builds from the rows alone."""
        conn.row_factory = None
        dates = "SELECT * FROM item_dates WHERE collection_id=? ORDER BY row_id"
        (text, path) = conn.execute(
            "SELECT m.manifest_text,c.manifest_path FROM collections c JOIN collection_manifests m USING (collection_id,manifest_version) "
            "WHERE c.collection_id=?", (collection_id,)).fetchone()
        kept = conn.execute(dates, (collection_id,)).fetchall()
        conn.execute("DELETE FROM item_dates WHERE collection_id=?", (collection_id,))
        conn.execute("UPDATE item_date_state SET ready=0,built_through=0 WHERE collection_id=?", (collection_id,))
        declared = collections.parse_manifest_bytes(self.root, path, text.encode())
        while conn.execute("SELECT 1 FROM item_date_state WHERE collection_id=? AND ready=0", (collection_id,)).fetchone():
            date_index.backfill(conn, declared)
        built = conn.execute(dates, (collection_id,)).fetchall()
        conn.rollback()
        return [] if built == kept else [f"dates built anew: {built}", f"dates that the save left: {kept}"]


@pytest.fixture(params=["nested", "root"])
def both(request, monkeypatch, tmp_path) -> Iterator[Both]:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    root = request.getfixturevalue("vault_root")
    # A new collection has the pages that show the whole of it.
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    held = tmp_path / "saves"
    held.mkdir()
    yield Both(root, held, monkeypatch)


def run(both: Both, body: Callable[[Both], Any]) -> None:
    async def served() -> None:
        async with Client(server_module.build_server(require_auth=False)) as both.server:
            await body(both)

    asyncio.run(served())


def told(asked: list[Asked]) -> str:
    """Each call that the engine made otherwise than Python, for the message of a failure."""
    return "\n\n".join(f"{each.tool} {json.dumps(each.args, ensure_ascii=False)}\n{each.wrong}" for each in asked if each.wrong)


UPKEEP, LEDGER = "Wharf upkeep", "Barge ledger"
UPKEEP_ID = "00000000-0000-4000-8000-000000000201"
AGREED = {"commitment": "committed", "horizon": "quarter"}
#: A plan whose items also have a number, a person who is asked and a day.
UPKEEP_FIELDS = {**CORE, "weight": "{type: number}", "assignee": "{type: string}", "due": "{type: date}"}
UPKEEP_ROLES = "dated: {due: due}\nfollow_up: {owner: assignee, vault_owner_default: true}\n"


def upkeep(more: str = UPKEEP_ROLES) -> str:
    return manifest(1, UPKEEP, UPKEEP_FIELDS, more=more, plan=True)


async def new_item(both: Both, title: str, **item: Any) -> str:
    key = await both.ask("add_plan_item", {"collection": UPKEEP, "why": WHY, "item": {"title": title, **item}})
    assert key is not None, title
    return key


async def change_item(both: Both, key: str, **change: Any) -> None:
    await both.ask("edit_plan_item", {"collection": UPKEEP, "why": WHY, "plan_item": both.id_of(key), **change})


def ref(key: str) -> str:
    return f"evermatter://plan/{UPKEEP_ID}/{key}"


def test_a_change_of_a_plan_that_names_no_field_of_it_is_not_reported_as_saved(both, binary):  # noqa: F811
    """A person asks to clear the assignee and to raise the priority, and the name of the field is misspelled. Python
    says that the plan has no such field. An engine that drops the name in silence answers "saved", so the person
    believes that nobody is asked any more, while the item still names somebody."""
    async def body(both: Both) -> None:
        await both.create(UPKEEP, upkeep(), plan=True)
        item = await new_item(both, "Tar the bollards", assignee="Quay warden")
        await change_item(both, item, changes={"asignee": None, "priority": "high"})
        await change_item(both, item, changes={"plan_id": None, "priority": "low"})

    run(both, body)
    asked = both.answers(binary)
    assert [each.is_saved for each in asked] == [True, False, False]
    assert not told(asked), told(asked)


def test_a_change_of_a_plan_that_changes_no_value_is_no_new_version(both, binary):  # noqa: F811
    """An agent sends the weight 3 again as 3.0, or 0.0 as -0.0. Python says that the update changes nothing. An engine
    that saves a version leaves a history that shows a change on a day on which nothing changed, and every id of the
    item that somebody holds is stale."""
    async def body(both: Both) -> None:
        await both.create(UPKEEP, upkeep(), plan=True)
        item = await new_item(both, "Tar the bollards", weight=3)
        await change_item(both, item, changes={"weight": 3.0})
        await change_item(both, item, changes={"weight": 0.0})
        await change_item(both, item, changes={"weight": -0.0})

    run(both, body)
    asked = both.answers(binary)
    assert [each.is_saved for each in asked] == [True, False, True, False]
    assert not told(asked), told(asked)


def test_a_link_to_no_page_that_is_sent_again_is_still_told(both, binary):  # noqa: F811
    """A row names a page that is not there, and an agent sends the same link again beside another change. Python says
    again that the link names no page. An engine that saves the row and says nothing of the link lets the person take
    it for a link that leads to a page."""
    async def body(both: Both) -> None:
        await both.create(LEDGER, manifest(2, LEDGER, {**LEDGER_FIELDS, "care": "{type: link}"}, key="vessel"))
        row = await new_row(both, "Zebra barge", item={"crew": 1, "care": "Zinc anode care"})
        await change_row(both, row, {"crew": 2, "care": "Zinc anode care"})

    run(both, body)
    asked = both.answers(binary)
    assert [each.is_saved for each in asked] == [True, True]
    assert not told(asked), told(asked)


def test_what_a_plan_refuses_is_refused_by_the_engine(both, binary):  # noqa: F811
    """No other test asks for these. Without one check each, the engine would store a child in another area than its
    parent, a new status of an item that is laid away, and a priority that the vault does not know."""
    async def body(both: Both) -> None:
        await both.create(UPKEEP, upkeep(), plan=True)
        areas = [await new_item(both, title, kind="area") for title in ("Upkeep of the wharf", "Care of the barges")]
        above = await new_item(both, "Reopen the slipway", kind="outcome", area=ref(areas[0]), status="active", **AGREED)
        child = {"kind": "initiative", "parent": ref(above), "status": "active", **AGREED}
        for title, area in (("Clear the silt", areas[1]), ("Shore up the wall", areas[0])):
            await both.ask("add_plan_item", {"collection": UPKEEP, "why": WHY, "item": {"title": title, "area": ref(area), **child}})
        idle = await new_item(both, "Oil the winch", kind="outcome", status="waiting", **AGREED)
        await change_item(both, idle, changes={"priority": "someday"})
        await change_item(both, idle, status="completed")
        await change_item(both, idle, changes={"lifecycle": "archived"})
        await change_item(both, idle, status="cancelled")

    run(both, body)
    asked = both.answers(binary)
    assert [each.is_saved for each in asked] == [True, True, True, False, True, True, False, True, True, False]
    assert not told(asked), told(asked)


def test_the_agenda_gets_no_empty_owner_and_no_row_before_its_turn(both, binary, monkeypatch):  # noqa: F811
    """No other test asks for these. An item whose assignee is an empty text has no owner on the agenda. While the index
    of the dates is built anew, a row that the build has not reached is the build's."""
    monkeypatch.setattr(date_index, "backfill", lambda *_args, **_named: False)

    async def body(both: Both) -> None:
        await both.create(UPKEEP, upkeep(), plan=True)
        item = await new_item(both, "Tar the bollards", assignee="", due="2026-02-03")
        await change_item(both, item, changes={"assignee": "Quay warden"})
        await change_item(both, item, changes={"assignee": ""})
        # What the upgrade of an older store leaves behind (`date_index.seed`), until the build has run.
        with contextlib.closing(sqlite3.connect(connection.store_path(both.root))) as conn, conn:
            conn.execute("DELETE FROM item_dates")
            conn.execute("UPDATE item_date_state SET ready=0,built_through=0")
        assert both.rows("SELECT ready,built_through FROM item_date_state") == [(0, 0)]
        await change_item(both, item, changes={"due": "2026-02-04"})
        assert both.rows("SELECT * FROM item_dates") == []

    run(both, body)
    monkeypatch.undo()
    asked = both.answers(binary, is_built=False)
    assert ["refused" in each.made for each in asked] == [False] * 4
    assert not told(asked), told(asked)


#: A register with an inner object that needs a name, and with numbers of each kind.
LEDGER_FIELDS = {
    "vessel": "{type: string, required: true}", "tons": "{type: number}", "crew": "{type: integer}", "note": "{type: string}",
    "keeper": "{type: object, properties: {since: {type: date}, name: {type: string, required: true}}}"}


async def change_row(both: Both, key: str, changes: dict[str, Any], **more: Any) -> None:
    await both.ask("edit_record", {"collection": LEDGER, "why": WHY, "record": both.id_of(key), "changes": changes, **more})


async def new_row(both: Both, vessel: str, **more: Any) -> str:
    item = {"vessel": vessel, **more.pop("item", {})}
    key = await both.ask("add_record", {"collection": LEDGER, "why": WHY, "item": item, **more})
    assert key is not None, vessel
    return key


def test_a_row_keeps_its_key_its_object_and_its_time_as_python_rules(both, binary):  # noqa: F811
    """No other test asks for these. Without one check each, the engine would give a vessel that was taken back a second
    row, store a keeper without a name, and date a value by a text of the day where a later hour of that day is known."""
    async def body(both: Both) -> None:
        await both.create(LEDGER, manifest(2, LEDGER, LEDGER_FIELDS, key="vessel"))
        gone = await new_row(both, "Quay lamp")
        await change_row(both, gone, {"vessel": "Quay light"})
        await both.server.call_tool(*public_call("record_memory", {
            "action": "retract", "collection": LEDGER, "item_id": both.id_of(gone), "why": WHY}))
        assert both.rows("SELECT retracted_txn IS NOT NULL FROM item_rows") == [(1,)]
        await both.ask("add_record", {"collection": LEDGER, "why": WHY, "item": {"vessel": "Quay light", "crew": 2}})
        await both.ask("add_record", {"collection": LEDGER, "why": WHY, "item": {"vessel": "Quay lamp", "crew": 3}})
        row = await new_row(both, "Zebra barge", item={"crew": 1}, effective_at="2026-01-01")
        await change_row(both, row, {"keeper": {"name": None, "since": "2026-01-02"}})
        await change_row(both, row, {"crew": 2}, effective_at="2026-02-01T10:00:00Z")
        await change_row(both, row, {"crew": 3}, effective_at="2026-02-01")
        await change_row(both, row, {"crew": 4}, effective_at="2026-02-01T09:00:00Z")

    run(both, body)
    asked = both.answers(binary)
    assert ["refused" in each.made for each in asked] == [False, False, False, True, False, True, False, False, False]
    assert asked[3].made == {"refused": "args_unported"}  # and not at the store's own rule, after the save began
    assert not told(asked), told(asked)


def test_a_number_that_yaml_spells_in_another_way_is_not_the_engines(both, binary):  # noqa: F811
    """No other test asks for these. The engine leaves a very large or small fraction to Python. If it took one, the row
    must still be what Python stores."""
    async def body(both: Both) -> None:
        await both.create(LEDGER, manifest(2, LEDGER, LEDGER_FIELDS, key="vessel"))
        row = await new_row(both, "Zebra barge", item={"tons": 0.0001})
        for number in (5e-05, 1e16, 99999999999999.5):
            await change_row(both, row, {"tons": number})

    run(both, body)
    asked = both.answers(binary)
    assert ["refused" in each.made for each in asked] == [False, True, True, False]
    assert not told(asked), told(asked)


PHASE = """schema_version: 1
entries:
  kind.phase:
    attributes: {{parents: [{}]}}
"""


def test_an_item_from_before_a_stricter_rule_of_the_vault_can_still_be_changed(both, binary):  # noqa: F811
    """No other test asks for this. The vault gives its own kind of item a stricter rule for the parent. An item from
    before the rule keeps its parent when only its priority changes, and a new item has to follow the rule."""
    async def body(both: Both) -> None:
        rules = f"{both.plans.removesuffix('Planning')}_Schema/planning-values.yaml"
        await asyncio.to_thread(save, both.root, rules, PHASE.format("outcome, phase"))
        await both.create(UPKEEP, upkeep(), plan=True)
        above = await new_item(both, "Reopen the slipway", kind="outcome", status="active", **AGREED)
        phase = {"kind": "phase", "parent": ref(above), "status": "active", **AGREED}
        old = await new_item(both, "Clear the silt", **phase)
        await asyncio.to_thread(save, both.root, rules, PHASE.format("phase"))
        await change_item(both, old, changes={"priority": "high"})
        await both.ask("add_plan_item", {"collection": UPKEEP, "why": WHY, "item": {"title": "Shore up the wall", **phase}})

    run(both, body)
    asked = both.answers(binary)
    assert [each.is_saved for each in asked] == [True, True, True, False]
    assert ["refused" in each.made for each in asked] == [False, False, False, True]
    assert not told(asked), told(asked)


def test_a_refused_change_is_repaired_only_in_its_own_row(both, binary):  # noqa: F811
    """No other test asks for these. A repair that names a refused change of another row would write that row's values
    here, and one of a change that also took a field away would leave the field."""
    async def body(both: Both) -> None:
        await both.create(LEDGER, manifest(2, LEDGER, LEDGER_FIELDS, key="vessel"))
        first = await new_row(both, "Zebra barge", item={"crew": 1, "note": "Laid up."})
        second = await new_row(both, "Anchor buoy", item={"crew": 1, "note": "Afloat."})
        await change_row(both, first, {"crew": "many", "tons": 3})
        other = await both.refused()
        await change_row(both, second, {"crew": 4}, held=other)
        await change_row(both, first, {"crew": "many", "tons": 3}, options={"delete_fields": ["note"]})
        await change_row(both, first, {"crew": 4}, held=await both.refused())

    run(both, body)
    asked = both.answers(binary)
    assert ["refused" in each.made for each in asked] == [False, False, True, True, True, True]
    assert [each.is_saved for each in asked] == [True, True, False, False, False, True]
    assert not told(asked), told(asked)


# The generator: small collections and calls drawn from a seed. Each value is one that some reader or writer of text,
# numbers or dates takes for another.

TEXTS = ["Quay lamp", "quay lamp", " Quay lamp", "Quay lamp ", "Quay  lamp", "\u00c9tude pier", "E\u0301tude pier", "\ufb01n buoy", "\u1100\u1161\u11a8 dock",
         "x\u0307\u0323 rope", "", " ", "\n", "one\ntwo", "one\n\n  two\n", "- item", "# note", "key: value", "a: b: c", "'", '"quoted" text', "\\ back", "~", "null", "NO", "yes", "true",
         "0x1F", "1e3", "12:30:45", "2026-01-02", "2026-01-02T03:04:05Z", "012", "1_000", ".5", "=", "<<", "!!str x", "&a *a", "@at", "`tick`", "%pct", "{a: b}", "[a, b]", "---", "a\n---\nb", "...", "| pipe", "> fold",
         "a # b", "a #b", "trailing:", "?", "? key", "-", "\U0001f6a2 ship", "\u05e9\u05dc\u05d5\u05dd", "\u0645\u0631\u062d\u0628\u0627 \u0628\u0643", "\u65e5\u672c \u8a9e", "\u00a0", "a\u00a0b", "\u200b zero", "\u200f mark", "x" * 90 + " " + "y" * 90, ("word " * 60).strip(),
         "word " * 40 + "\n  " + "tail " * 40, "[[Quay lamp]]", "\u0130stanbul quay", "\u00df street", "a\tb", "a\r\nb", "\x00", "\x85", "\u2028", "\ufeffx", "9" * 30, "x" * 3000, "Zebra crossing", "apple pie"]
DATES = ["2026-01-02", "2026-12-31", "2027-01-01", "0001-01-01", "9999-12-31", "2024-02-29", "20260102", "2026-W01-1", "2026-03-29", "2026-10-25", "2026-1-2", "2026-02-30", " 2026-01-02", "1969-12-31", "2026-01-02T00:00:00Z"]
TIMES = ["2026-01-02T03:04:05Z", "2026-01-02T03:04:05.120+02:00", "2026-01-02T03:04:05.5-03:00", "2026-03-29T02:30:00+01:00", "2026-10-25T02:30:00+02:00", "2026-01-02T03:04:05", "2026-01-02 03:04:05Z", "2026-01-02T03:04Z",
         "2026-01-02T03:04:05.123456789Z", "2026-01-02T03:04:05+00:00", "2026-01-02T03:04:05-00:00", "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00", "9999-12-31T23:59:59.999999Z", "2026-01-02T24:00:00Z", "2026-01-02t03:04:05z", "2026-01-02", "2026-01-02T03:04:05,5Z",
         "2026-01-02T03:04:05.000000Z", "2026-01-02T03:04:05+0200", "2026-01-02T03:04:05+02:00:30", "0001-01-01T00:00:00Z", "2026-12-31T23:30:00-05:00", "2027-01-01T00:30:00+05:00", "2026-01-02T03:04:60Z"]
INTS = [0, 1, -1, 7, 2**31, 2**53, 2**53 + 1, 2**63 - 1, 2**63, -2**63, -2**63 - 1, 10**30, 3.0, -0.0, "3", True]
NUMS = [0, 1, 3, 3.0, 0.0, -0.0, 0.1 + 0.2, 1e-7, 1e-4, 9.9e-5, 1.5, -2.5, 1e14, 1e15, 1e16, 1e22, 2**53 + 1, 2**63, 1.7976931348623157e308, 5e-324, "1.5", 123456789.123456789, True, 12]
ENUMS = [["sloop", "ketch", "Ketch", "yes", ""], [2, 2.0, "2", True, 0, False, 0.0], ["caf\u00e9 bar", "cafe\u0301 bar"], [1.5, -0.0, "none", 10**6]]
SHELF_ID = "00000000-0000-4000-8000-000000000209"
STANDING = [
    {}, {"status": "active", **AGREED}, {"status": "waiting", **AGREED}, {"status": "planned", "commitment": "considering"},
    {"status": "completed", **AGREED}, {"status": "cancelled"}, {"status": "active"}, {"commitment": "committed"},
    {"lifecycle": "archived"}, {"lifecycle": "active"}, {"status": "completed", "lifecycle": "archived", **AGREED}]


class Drawn:
    """Collections and calls from one seed."""

    def __init__(self, both: Both, seed: int) -> None:
        self.both, self.draw = both, random.Random(seed)
        self.calm = self.draw.choice([0.6, 0.85, 0.95])  # how many of the values are ordinary ones
        self.is_dense = self.draw.random() < 0.4  # many dated changes of few rows
        self.registers: list[tuple[str, dict[str, Any], list[str], str]] = []
        self.plan: dict[str, Any] = {}
        self.stamps: list[str] = []
        self.held: list[tuple[str, dict[str, Any], str]] = []
        self.kinds: dict[str, str] = {}
        self.sent: dict[str, dict[str, Any]] = {}  # what a caller remembers of a row, and may send again

    def chance(self, part: float) -> bool:
        return self.draw.random() < part

    def mixed(self, values: dict[str, Any]) -> dict[str, Any]:
        """The same values in another order: a caller sends the names as they come."""
        items = list(values.items())
        self.draw.shuffle(items)
        return dict(items)

    def fields(self) -> dict[str, Any]:
        draw = self.draw
        keeper = {"name": {"type": "string", "required": True}, "since": {"type": "date"}, "ages": {"type": "array", "items": {"type": "integer"}}}
        fields = {
            "tons": {"type": "number"}, "crew": {"type": "integer"}, "afloat": {"type": "boolean"}, "built": {"type": "date"},
            "moored": {"type": "datetime"}, "rig": {"type": "enum", "enum": draw.choice(ENUMS)}, "note": {"type": "string"},
            "berths": {"type": "array", "items": {"type": draw.choice(["string", "number", "date", "integer"])}},
            "keeper": {"type": "object", "properties": keeper}, "Zone": {"type": "date"}, "anchor": {"type": "datetime"},
            "caf\u00e9": {"type": "string"}, "extra": {"type": "object"},
            "care": {"type": "link"}, "ballast": {"type": "number", "unit": "kilogram"}}
        if self.chance(0.3):
            fields["note"]["required"] = True
        kept = {name: fields[name] for name in draw.sample(list(fields), draw.randrange(5, 15))}
        return self.mixed({"vessel": {"type": "string", "required": True}, **kept})

    def value(self, spec: dict[str, Any]) -> Any:
        draw = self.draw
        if self.chance(0.05):
            return None
        is_calm = self.chance(self.calm)
        match spec["type"]:
            case "string" | "link":
                return draw.choice(TEXTS[:9] if is_calm else TEXTS)
            case "number":
                return draw.choice([*NUMS[:6], 12, 1.5, -2.5] if is_calm else NUMS)
            case "integer":
                return draw.randrange(-3, 9) if is_calm else draw.choice(INTS)
            case "boolean":
                return self.chance(0.5)
            case "date":
                return draw.choice(DATES[:6] if is_calm else DATES)
            case "datetime":
                return draw.choice(TIMES[:5] if is_calm else TIMES)
            case "enum":
                return draw.choice([*spec["enum"], *([] if is_calm else ["outside"])])
            case "array":
                made = [self.value(spec["items"]) for _ in range(draw.randrange(4))]
                return made + made[:1] if self.chance(0.3) else made
        if "properties" in spec:
            made = {name: self.value(inner) for name, inner in spec["properties"].items() if self.chance(0.8)}
            if self.chance(0.2):
                made[draw.choice(["zz extra", "<<", "1", "k" * 140, "\u00e9", "e\u0301"])] = draw.choice([1, [1, {"b": 2, "a": -0.0}], None])
            return self.mixed(made)
        return {draw.choice(TEXTS[:60]): draw.choice([1, -0.0, "x y", [1, [2]], {"b": 1, "a": {"z": 1, "c": 2}}, None, True])
                for _ in range(draw.randrange(4))}

    def some(self, fields: dict[str, Any], low: int = 0, high: int = 6) -> dict[str, Any]:
        names = self.draw.sample(list(fields), min(len(fields), self.draw.randrange(low, high)))
        return {name: self.value(fields[name]) for name in names}

    def again(self, key: str, changes: dict[str, Any]) -> dict[str, Any]:
        """The changes, sometimes with values that the row has already."""
        known = self.sent.setdefault(key, {})
        names = self.draw.sample(sorted(known), min(len(known), 3)) if self.chance(0.3) else []
        return self.mixed({**{name: known[name] for name in names}, **changes})

    def when(self) -> dict[str, Any]:
        draw, turn = self.draw, self.draw.random()
        if turn < (0.15 if self.is_dense else 0.45):
            return {}
        if self.stamps and self.chance(0.4 if self.is_dense else 0.25):
            return {"effective_at": draw.choice(self.stamps)}
        if not self.is_dense and self.chance(0.25):
            return {"effective_at": draw.choice(DATES + TIMES)}
        at = dt.datetime.now(dt.UTC) - dt.timedelta(days=draw.randrange(-1, 8 if self.is_dense else 60), seconds=draw.randrange(86400))
        text = draw.choice([at.date().isoformat(), at.strftime("%Y-%m-%dT%H:%M:%SZ"), at.strftime("%Y-%m-%dT%H:%M:%S.120000+02:00")])
        self.stamps.append(text)
        return {"effective_at": text}

    def body(self) -> dict[str, Any]:
        bodies = [*TEXTS, "Seen from the pier.\r\n\n[[Quay lamp]] e\u0301 `<b>`\n", "---\nx: 1\n---\n", "line\n" * 50]
        return {"body": self.draw.choice(bodies)} if self.chance(0.3) else {}

    async def register(self, number: int, title: str) -> None:
        draw, fields = self.draw, self.fields()
        plain = [name for name, spec in fields.items() if spec["type"] not in ("array", "object", "link") and "unit" not in spec]
        key = ["vessel"] if self.chance(0.5) else draw.sample(plain, draw.randrange(1, min(4, len(plain))))
        more, days = "", [name for name, spec in fields.items() if spec["type"] in ("date", "datetime")]
        if days and self.chance(0.8):
            roles = dict(zip(draw.choice([["due"], ["starts", "ends"], ["starts", "due", "ends"]]), draw.sample(days, len(days)), strict=False))
            more += f"dated: {json.dumps(roles)}\n"
        if self.chance(0.4):
            more += "views:\n  Large crews:\n    query: {columns: [vessel]}\n"
        if self.chance(0.3):
            more += f"indexes:\n  by_it:\n    keys: [{{field: {draw.choice(plain)}}}]\n"
        said = {name: json.dumps(spec, ensure_ascii=False) for name, spec in fields.items()}
        await self.both.create(title, manifest(number, title, said, key=", ".join(key), more=more, version=draw.choice([1, 3])))
        self.registers.append((title, fields, key, f"00000000-0000-4000-8000-0000000002{number:02x}"))

    async def slipway(self) -> None:
        more = {"due": {"type": self.draw.choice(["date", "datetime"])}, "put_off": {"type": "date"}, "assignee": {"type": "string"},
                "weight": {"type": "number"}, "size": {"type": "enum", "enum": self.draw.choice(ENUMS)}, "asked": {"type": "array", "items": {"type": "string"}}}
        if self.chance(0.7):
            more |= {"window_start": {"type": "date"}, "window_end": {"type": "date"}}
        head = "dated: {due: due}\nfollow_up: {owner: assignee, deferred_until: put_off, vault_owner_default: true}\n" if self.chance(0.7) else ""
        said = {**CORE, **{name: json.dumps(spec, ensure_ascii=False) for name, spec in more.items()}}
        await self.both.create("Slipway plan", manifest(9, "Slipway plan", self.mixed(said), more=head, plan=True), plan=True)
        self.plan = more

    def item(self, *, is_new: bool) -> dict[str, Any]:
        """What a caller says of a plan item: mostly sound, sometimes a relation or a value that no plan takes."""
        draw, made = self.draw, self.some(self.plan)
        is_sound = self.chance(0.75)
        if is_sound and is_new:
            kind = draw.choice(["outcome", "outcome", "initiative", "work-item"])
            ups = [key for key, above in self.kinds.items() if above == {"initiative": "outcome", "work-item": "initiative"}.get(kind)]
            made |= {"kind": kind if ups else "outcome", **draw.choice(STANDING[:6])}
            if ups and self.chance(0.8):
                made["parent"] = f"{draw.choice(['evermatter', 'exomem'])}://plan/{SHELF_ID}/{draw.choice(ups)}"
        elif is_sound:
            made |= draw.choice(STANDING) if self.chance(0.3) else {"priority": draw.choice(["high", "low", "none"])}
        else:
            made |= {name: draw.choice(values) for name, values in {
                "kind": ["outcome", "initiative", "work-item", "area", "phase", None], "priority": ["high", "urgent", None],
                "health": ["on-track", "at-risk", None], "sails": [None, "x"], "plan_id": [None, "x"]}.items() if self.chance(0.15)}
            for name in ("parent", "area"):
                if self.kinds and self.chance(0.25):
                    made[name] = draw.choice([f"evermatter://plan/{SHELF_ID}/{draw.choice(list(self.kinds))}", f"evermatter://plan/{SHELF_ID}/{SHELF_ID}", "", None])
        if is_new or self.chance(0.1):
            made["title"] = f"{draw.choice(TEXTS)} {draw.randrange(200)}" if is_sound else draw.choice(TEXTS)
        return self.mixed(made)

    async def change_plan(self) -> None:
        if not self.kinds or self.chance(0.35):
            item = self.item(is_new=True)
            key = await self.both.ask("add_plan_item", {"collection": "Slipway plan", "why": WHY, "item": item, **self.body()})
            if key is not None:
                self.kinds[key] = item.get("kind", "work-item")
            return
        key = self.draw.choice(list(self.kinds))
        args = {"collection": "Slipway plan", "why": WHY, "plan_item": self.both.id_of(key)}
        if self.chance(0.25):
            args["status"] = self.draw.choice(["active", "waiting", "completed", "cancelled", "planned", "candidate", "sunk"])
        else:
            args |= {"changes": self.again(key, self.item(is_new=False)), **self.body()}
        if await self.both.ask("edit_plan_item", args) is not None:
            self.sent.setdefault(key, {}).update(args.get("changes", {}))

    async def retract(self, title: str, key: str) -> None:
        await self.both.server.call_tool(*public_call("record_memory", {
            "action": "retract", "collection": title, "item_id": self.both.id_of(key), "why": WHY}), raise_on_error=False)

    async def change_register(self) -> None:
        draw, both = self.draw, self.both
        title, fields, natural, collection = draw.choice(self.registers)
        rows = [key for (key,) in both.rows("SELECT item_key FROM items WHERE collection_id=?", collection)]
        known = {held for (held,) in both.rows("SELECT held_id FROM held_candidates")}
        if self.held and self.chance(0.5):
            tool, args, held = self.held.pop()
            assert await both.refused()
            fields = next(fields for name, fields, _, _ in self.registers if name == args["collection"])
            args = {**args, "held": held, "item" if tool == "add_record" else "changes": self.some(fields, 1), **self.when()}
            if "record" in args:
                args["record"] = both.id_of(args["record"])
            await both.ask(tool, args)
            return
        if rows and self.chance(0.06):
            return await self.retract(title, draw.choice(rows))
        args = {"collection": title, "why": WHY}
        if not rows or self.chance(0.35):
            item = {**{name: self.value(fields[name]) for name in natural if self.chance(0.85)}, **self.some(fields)}
            item["vessel"] = f"{draw.choice(TEXTS[:9])} {draw.randrange(12)}" if self.chance(0.8) else draw.choice(TEXTS)
            tool, more = "add_record", {"item": self.mixed(item), **self.when(), **self.body()}
        else:
            key = draw.choice(rows[:2] if self.is_dense else rows)
            args["record"], more = both.id_of(key), {"changes": self.again(key, self.some(fields)), **self.when()}
            if "effective_at" in more and self.chance(0.15):
                saved = "SELECT t.transition_id FROM txns t JOIN audit_effects e USING (txn_id) WHERE e.item_key=? ORDER BY t.txn_id DESC LIMIT 4"
                more["options"] = {"corrects": draw.choice(both.rows(saved, key))[0]}
            tool = "edit_record"
        made = await both.ask(tool, {**args, **more})
        if made is not None:
            self.sent.setdefault(made, {}).update(more.get("item", more.get("changes")))
        kept = {**args, "record": key} if tool == "edit_record" else args
        self.held += [(tool, kept, held) for (held,) in both.rows("SELECT held_id FROM held_candidates") if held not in known]


async def drawn(both: Both, seed: int, count: int) -> None:
    calls = Drawn(both, seed)
    await calls.register(1, "Wharf ledger")
    await calls.register(2, "Anchor book")
    await calls.slipway()
    while len(both.calls) < count:
        await (calls.change_register() if calls.chance(0.5) else calls.change_plan())


SEEDS = range(*map(int, os.environ.get("SAVE_SEEDS", "7:8").split(":")))


@pytest.mark.parametrize("seed", SEEDS)
def test_the_engine_stores_what_python_stores_for_calls_drawn_from_a_seed(both, binary, seed):  # noqa: F811
    """Any call at all: the same rows in every table, the same stored answer and the same date index, or a refusal."""
    run(both, lambda both: drawn(both, seed, int(os.environ.get("SAVE_CALLS", "50"))))
    asked = both.answers(binary)
    tally = Counter((each.tool, each.is_saved, each.made.get("refused", "saved")) for each in asked)
    print(json.dumps({" ".join(map(str, name)): number for name, number in sorted(tally.items())}))
    compared = {tool.split("_")[1] for (tool, is_saved, made) in tally if is_saved and made == "saved"}
    assert compared == {"record", "plan"}, tally
    assert sum(number for (_, is_saved, made), number in tally.items() if is_saved and made == "saved") >= 10, tally
    assert not told(asked), told(asked)
