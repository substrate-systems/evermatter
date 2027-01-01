"""The engine saves a row with fields that its collection lacks as Python does: the revision first, then the row.

Such a call is two transactions of the chain, which Python stores in one commit for a row and in two for an item of a
plan. Each case goes to the public tool of a Python server, with a copy of the store before the first of the two and
after the second. The engine then saves the same call on the first copy
(`test_record_saves.py` says how), and every table must be equal. A call that the engine does not take must come back by
the name that its case gives. All of this happens twice: in collections that have a cell for each value of a row, and in
those of an older release, which keep a row as one document.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_fields.py``.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from collections.abc import Callable
from contextlib import closing, nullcontext
from pathlib import Path
from typing import Any

import pytest
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import HARBOR, LINKS, PUBLIC, call, collection
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import (
    BOOK,
    DRIVER,
    HARBOR_WHY,
    NEW,
    OVERTAKEN,
    PLAN_WHY,
    PLANNING,
    RECORDS,
    SMALL,
    SMALL_PLAN,
    TIDES,
    VESSELS,
    add,
    change,
    compared,
    edit,
    pages,  # noqa: F401
    plan,
    replan,
    row_id,
    store,  # noqa: F401
    tables,
)
from test_save_protocol import client, grant  # noqa: F401

from evermatter import (
    capabilities,
    envelope,
    save_protocol,
    save_state_fields,
    save_state_records,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import connection, typed_storage, views, writer

pytestmark = pytest.mark.timeout(900)
WORKS = f"{RECORDS}/Harbor/_collection.md"


def _named(manifest: str, title: str, number: int) -> str:
    """The manifest as that of another collection."""
    manifest = re.sub(r"(?<=\nexomem_id: ).*", f"00000000-0000-4000-8000-{number:012x}", manifest)
    return re.sub(r"(?<=\ntitle: ).*", title, manifest)


#: Comments after the last field, and a saved view that follows it.
NOTED = _named(HARBOR.replace("  natural_key: [vessel]\n", "").replace(
    "    note: {type: string}\n---\n", """    note:
      type: string # in plain words
    # Ask Ines before a field is added.

# The rows are known by their vessel.
  natural_key:
  - vessel
views:
  Large crews: # above ten
    query: {columns: [vessel, crew]}
---

# Noted works

Kept by the harbor.
"""), "Noted works", 0xE1)
#: The fields end the header, and the id has the name that a new manifest gives it.
LAST = _named(HARBOR, "Last works", 0xE2).replace("\nexomem_id:", "\nevermatter_id:")
FLOW = _named(re.sub(r"  fields:\n.*(?=---\n)", "  fields: {vessel: {type: string, required: true}}\n", HARBOR, flags=re.S), "Flow works", 0xE3)
WIDE = _named(HARBOR.replace("    note:", "".join(f"    c{at}: {{type: string}}\n" for at in range(11)) + "    note:"), "Wide works", 0xE4)
LINES = _named(HARBOR, "Line works", 0xE5).replace("\n", "\r\n")
TITLED = _named(HARBOR, "Titled works", 0xEA)
#: The reader of the engine takes no comment here, so no save of the collection is its.
BESIDE = _named(HARBOR.replace("item_schema:\n", "item_schema: # the columns\n"), "Beside works", 0xE9)
#: The rows of a field have columns of their own, which a new field of the collection changes nothing about.
SOUNDED = _named(HARBOR.replace("item_schema:\n", """record_presentation:
  version: 1
  summary: [vessel]
  tables:
    - {field: soundings, columns: [{field: depth, type: number}, {field: source, type: link, link_kind: note}]}
item_schema:
""").replace("    note:", "    soundings: {type: array, items: {type: object}}\n    note:"), "Sounded works", 0xEB)
INDEXED = _named(VESSELS, "Indexed works", 0xE6)
#: A plan that says when a window ends and not when it starts, one that says both, and one that dates its items otherwise.
HALF = _named(SMALL_PLAN.replace("    parent: {type: string}\n", "    parent: {type: string}\n    window_end: {type: date}\n"), "Half plan", 0xE7)
DATED = _named(HALF.replace("item_schema:", "dated: {starts: begins, ends: window_end}\nitem_schema:").replace(
    "    window_end:", "    begins: {type: date}\n    window_end:"), "Dated plan", 0xE8)
COLLECTIONS = {
    WORKS: (HARBOR, []), f"{RECORDS}/Noted/_collection.md": (NOTED, [{"vessel": "Skua", "crew": 12}]),
    f"{RECORDS}/Last/_collection.md": (LAST, [{"vessel": "Skua"}]), BOOK: (TIDES, [{"vessel": "Skua", "built": "2026-01-02"}]),
    f"{RECORDS}/Flow/_collection.md": (FLOW, []), f"{RECORDS}/Wide/_collection.md": (WIDE, []),
    f"{RECORDS}/Indexed/_collection.md": (INDEXED, []),
    f"{RECORDS}/Beside/_collection.md": (BESIDE, []), f"{RECORDS}/Titled/_collection.md": (TITLED, []),
    f"{RECORDS}/Sounded/_collection.md": (SOUNDED, []),
    f"{RECORDS}/Pilots/_collection.md": (LINKS, []),
}
PLANS = {SMALL: SMALL_PLAN, f"{PLANNING}/Half plan/_collection.md": HALF, f"{PLANNING}/Dated plan/_collection.md": DATED}


def new(*names: str, **more: Any) -> dict[str, Any]:
    return {"new_fields": list(names), **more}


CASES = [
    add("one_field", item={"vessel": "Heron", "draught": "deep"}, options=new("draught")),
    # The fields are declared in the order in which the call names them.
    add("two_fields", item={"vessel": "Brent", "seen on": "2026-01-02", "mean_low": 1.5, "crew": 2}, options=new("mean_low", "seen on")),
    # Neither the row nor the call has them in the order of the alphabet, and the two orders differ.
    add("three_fields", collection="Last works", item={"wharf": "north", "vessel": "Avocet", "anchor": 2, "mast": "oak"}, options=new("mast", "wharf", "anchor")),
    add("two_fields_as_the_row_has_them", collection="Last works", item={"vessel": "Bittern", "stern": "round", "bow": "sharp"}, options=new("stern", "bow")),
    add("a_number_and_a_flag", item={"vessel": "Curlew", "tally": 3, "sold": False}, options=new("tally", "sold")),
    add("no_plain_date", item={"vessel": "Eider", "week": "2026-W01-1", "draught": "Étude\n\"deep\""}, options=new("week"), body="Seen.\n"),
    # The row has a value beside its columns now.
    edit("a_second_save", "Heron", changes={"draught": "shallow", "crew": 3}),
    edit("a_column_alone", "Heron", changes={"crew": 4}),
    edit("a_null_beside_the_columns", "Heron", changes={"draught": None}),
    edit("a_field_of_an_edit", "Heron", changes={"pilot": "Ines", "crew": 5}, options=new("pilot")),
    # A text that is the name of another row, and a flag, which the call names in another order.
    edit("a_text_and_a_flag", "Curlew", changes={"copy_of": "Heron", "copied": False}, options=new("copied", "copy_of")),
    edit("a_field_at_a_past_time", "Brent", changes={"depth": 2.5}, options=new("depth"), effective_at="2026-01-02"),
    add("a_field_that_exists", item={"vessel": "Fulmar", "draught": "deep"}, options=new("draught")),
    edit("a_field_of_an_edit_that_exists", "Fulmar", changes={"draught": "low"}, options=new("draught")),
    add("one_that_exists_and_one_new", item={"vessel": "Gannet", "draught": "deep", "keel": True}, options=new("draught", "keel")),
    add("no_new_field", item={"vessel": "Ibis"}, options={"new_fields": None}),
    add("comments_and_a_view", collection="Noted works", item={"vessel": "Heron", "draught": "deep"}, options=new("draught")),
    edit("comments_and_a_view_again", "Skua", collection="Noted works", changes={"seen": "2026-01-02"}, options=new("seen")),
    add("fields_at_the_end", collection="Last works", item={"vessel": "Heron", "draught": 2}, options=new("draught")),
    add("a_random_key", collection=BOOK, item={"vessel": "Dunlin", "draught": "deep"}, options=new("draught")),
    edit("a_key_of_three_parts", "Dunlin", collection=BOOK, changes={"built": "1998-05-04", "crew": 2, "keel": "oak"}, options=new("keel")),
    add("beside_a_child_table", collection="Sounded works", options=new("keel"),
        item={"vessel": "Heron", "soundings": [{"depth": 4.5, "source": "[[Quay]]"}], "keel": "oak"}),
    edit("a_child_table_and_a_field", "Heron", collection="Sounded works", changes={"soundings": [{"depth": 7}], "mast": 2}, options=new("mast")),
    # A row that was taken back comes back with a field that it did not have.
    change("taken_back", "retract", collection="Last works", row="Avocet"),
    add("back_with_a_field", collection="Last works", item={"vessel": "Avocet", "keel": True}, options=new("keel")),
    plan("no_window", "Paint the rail", collection="Pier plan"),
    plan("both_window_fields", "Paint the deck", collection="Pier plan", window_start="2026-01-02", window_end="2026-01-05"),
    replan("a_window_that_is_there", "Paint the rail", collection="Pier plan", changes={"window_start": "2026-01-03"}),
    plan("no_end", "Paint the keel", collection="Half plan"),
    # The collection has an end and gets a start, so Python dates all its rows again.
    plan("an_end_alone", "Paint the hull", collection="Half plan", window_end="2026-01-09"),
    replan("a_start_after_the_end_alone", "Paint the hull", collection="Half plan", changes={"window_start": "2026-01-03"}),
    plan("a_start_beside_other_dates", "Paint the bow", collection="Dated plan", window_start="2026-01-02", begins="2026-01-01"),
    replan("a_status", "Paint the bow", collection="Dated plan", status="waiting"),
    # What Python alone saves, or refuses. Most of these leave a refused row or a field behind.
    add("flow_fields", "collection_shape", collection="Flow works", item={"vessel": "Heron", "keel": "oak"}, options=new("keel")),
    add("a_comment_beside_the_schema", "collection_shape", collection="Beside works", item={"vessel": "Heron", "keel": "oak"},
        options=new("keel")),
    add("an_index", "collection_shape", collection="Indexed works", item={"vessel": "Heron", "keel": "oak"}, options=new("keel")),
    add("a_link_field", "collection_shape", collection="Pilots", item={"pilot": "Ines", "keel": "oak"}, options=new("keel")),
    add("too_many_fields", "args_unported", collection="Wide works", item={"vessel": "Heron", "keel": "oak"}, options=new("keel")),
    # The names of a page's own header. In a text, a tag marks nothing.
    *(add(f"named_{name}", collection="Titled works", item={"vessel": name, name: "x"}, options=new(name))
      for name in ("title", "updated", "evermatter_id")),
    # The first row with a class of its own declares the list, which the engine leaves to Python. The next row has the list.
    *(add(f"a_class_as_{name}", "args_unported", collection=works, item={"vessel": name, "sensitivity": value}, options=new("sensitivity"))
      for name, works, value in (("a_text", "Titled works", "health"), ("a_list", "Sounded works", ["health"]))),
    add("a_class_in_the_list", collection="Titled works", item={"vessel": "listed", "sensitivity": ["health"]}, options=new("sensitivity")),
    add("named_tags", collection=BOOK, item={"vessel": "tags", "tags": "x"}, options=new("tags")),
    add("named_projects", collection="Noted works", item={"vessel": "Merlin", "projects": "x"}, options=new("projects")),
    add("a_name_that_says_who_reads", "collection_shape", collection="Last works", item={"vessel": "Merlin", "classes": "x"}, options=new("classes")),
    # No earlier save gave a field that this one adds, so it has none to correct.
    edit("a_field_of_a_correction", "Brent", "args_unported", changes={"stay": 1}, corrects="a_field_at_a_past_time", options=new("stay")),
    edit("deleted_too", "Heron", "args_unported", changes={"stay": 1}, options=new("stay", delete_fields=["crew"])),
    add("a_reference", "args_unported", item={"vessel": "Merlin", "book": "Skua"}, options=new("book", references={"book": "Tide book"})),
    add("a_null", "args_unported", item={"vessel": "Merlin", "spar": None}, options=new("spar")),
    add("a_list", "args_unported", item={"vessel": "Merlin", "boom": ["a"]}, options=new("boom")),
    add("an_object", "args_unported", item={"vessel": "Merlin", "yard": {"a": 1}}, options=new("yard")),
    add("not_carried", "args_unported", item={"vessel": "Merlin"}, options=new("beam")),
    add("named_twice", "args_unported", item={"vessel": "Merlin", "beam": 1}, options=new("beam", "beam")),
    add("none_named", "args_unported", item={"vessel": "Merlin"}, options=new()),
    add("another_unknown_field", "args_unported", item={"vessel": "Merlin", "beam": 1, "mast": 2}, options=new("beam")),
    add("a_bad_value", "args_unported", item={"vessel": "Merlin", "beam": 1, "crew": "many"}, options=new("beam")),
    add("a_refused_row", "args_unported", item={"vessel": "Petrel", "crew": "many"}),
    add("a_held_row", "args_unported", held="a_refused_row", item={"crew": 2, "beam": 1}, options=new("beam")),
    *(add(f"name_{at}", "args_unported", item={"vessel": f"Tern {at}", name: "x"}, options=new(name))
      for at, name in enumerate(("Größe", "yes", "1", "2026-01-01", "a: b", "n" * 61, "record_id", "exomem_view", "ambiguous"))),
    add("a_measured_value", "args_unported", collection="Last works", item={"vessel": "Merlin", "beam": {"value": 3, "unit": "m"}}, options=new("beam")),
    add("beside_a_held_row", "collection_shape", item={"vessel": "Merlin", "stern": 1}, options=new("stern")),
]
#: They ask for a plan that has no window field, which each of the plans has by then.
BARE = {f"{PLANNING}/{name}/_collection.md": _named(SMALL_PLAN, name, 0xF0 + at) for at, name in enumerate(("First plan", "Second plan"))}
CASES += [
    plan("another_undeclared_field", "Paint the rail", "args_unported", collection="First plan", window_start="2026-01-02", berth="a"),
    plan("no_such_day", "Paint the rail", "args_unported", collection="First plan", window_start="2026-02-30"),
    plan("ends_first", "Paint the rail", "args_unported", collection="First plan", window_start="2026-01-03", window_end="2026-01-02"),
    plan("a_window_of_nothing", "Paint the rail", "args_unported", collection="First plan", window_start=None),
    plan("half_of_nothing", "Paint the rail", "args_unported", collection="First plan", window_start="2026-01-02", window_end=None),
    plan("a_start_alone", "Paint the rail", collection="Second plan", window_start="2026-01-02"),
]
# No title of a register is read any more once one manifest has these line breaks, so it comes last.
CASES.append(add("line_breaks_of_windows", "name_unresolved", collection="Line works", item={"vessel": "Heron", "keel": "oak"},
                 options=new("keel")))
PLANS |= BARE


class _Clock:
    """The module `datetime` with a clock that stands, so that both transactions of a call have one time."""

    def __init__(self) -> None:
        self.at: dt.datetime | None = None
        clock = self

        class Standing(dt.datetime):
            @classmethod
            def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
                return clock.at or dt.datetime.now(tz)

        self.datetime = Standing

    def __getattr__(self, name: str) -> Any:
        return getattr(dt, name)


@pytest.fixture(params=[typed_storage.TYPED_V2, typed_storage.JSON_V1])
def served(request, vault_root, tmp_path, monkeypatch):  # noqa: F811
    """What Python did for each case, in the folder that it gives the engine, for each way to keep a row."""
    held = tmp_path / "saves"
    held.mkdir()
    now: dict[str, Any] = {}
    publish, terminal, clock = views.PublicationBatch.publish, writer_lease.committed_terminal, _Clock()
    path = connection.store_path(vault_root)

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            with closing(sqlite3.connect(held / name)) as copy:
                conn.backup(copy)

    def before(name: str) -> None:
        copied(f"{name}.sqlite")
        for folder in (RECORDS, PLANNING):
            shutil.copytree(vault_root / folder, held / f"{name}.files" / folder, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(".exomem-*"))  # an installation of a page takes these away

    def is_quiet() -> bool:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute("SELECT NOT EXISTS(SELECT 1 FROM projection_state WHERE state!='current')").fetchone() == (1,)

    def saving(leaf: Any) -> Any:
        def held_open(self: Any, *args: Any, **named: Any) -> Any:
            # The first transaction of the call has begun, so the projector of the views adds nothing before it.
            if "name" in now and "thread" not in now and self.connection.in_transaction:
                now["thread"] = threading.get_ident()
                before(now["name"])
            return leaf(self, *args, **named)
        return held_open

    def publishing(self: Any) -> Any:
        if now.get("thread") == threading.get_ident() and self.committed:
            copied(f"{now['name']}.after")  # the last transaction of the call leaves it
        return publish(self)

    def answering(*args: Any, **named: Any) -> Any:
        made = terminal(*args, **named)
        if "name" in now:
            now["terminal"] = json.loads(json.dumps(made))
        return made

    monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
    # A revision asks for its request first, and a row for its collection.
    for name in ("_identity", "_identified_collection"):
        monkeypatch.setattr(writer.CollectionWriter, name, saving(getattr(writer.CollectionWriter, name)))
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)
    monkeypatch.setattr(writer, "dt", clock)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            for manifest_path, (manifest, rows) in COLLECTIONS.items():
                await collection(server, manifest_path, manifest, rows)
            for manifest_path, manifest in PLANS.items():
                await call(server, "plan_memory", {
                    "action": "create", "manifest_path": manifest_path, "manifest_text": manifest, "why": PLAN_WHY})
            refused: dict[str, str] = {}
            transitions: dict[str, str] = {}
            for case in CASES:
                args = case.args.get("arguments", case.args)
                if args["collection"] == "Line works":
                    await collection(server, f"{RECORDS}/Lines/_collection.md", LINES, [])
                if case.row is not None:
                    named = await row_id(server, "Tide book" if args["collection"] == BOOK else args["collection"], case.row)
                    args[{"edit_plan_item": "plan_item", "change_records": "item_id"}.get(case.tool, "record")] = named
                if case.corrects is not None:
                    args["options"]["corrects"] = transitions[case.corrects]
                if case.held is not None:
                    (case.args["held"],) = [kept_id for kept_id, name in refused.items() if name == case.held]
                await asyncio.to_thread(saves.until, is_quiet, 60)
                before(case.name)
                with capabilities.active_surface(PUBLIC):
                    state = await asyncio.to_thread(save_state_records.state, vault_root, plans="plan_item" in case.tool, call=case.args)
                clock.at = dt.datetime.now(dt.UTC).replace(microsecond=0)
                if case.reason is None:
                    now["name"] = case.name
                result = await server.call_tool(saves.tool(case.tool), case.args, raise_on_error=False)
                clock.at = None
                # A case that Python refused although the engine is to save it proves nothing.
                assert case.reason is not None or "terminal" in now, (case.name, result.structured_content)
                with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
                    for (kept_id,) in conn.execute("SELECT held_id FROM held_candidates"):
                        refused.setdefault(kept_id, case.name)
                state["record"]["vault"] = str(held / f"{case.name}.files")
                kept = {**now, "tool": case.tool, "args": case.args, "state": state}
                now.clear()
                if stated := kept.get("terminal", {}).get("leaf_result", {}).get("timeline"):
                    transitions[case.name] = stated["transition_id"]
                kept["given"] = _given(held / f"{case.name}.after", kept.get("terminal"))
                (held / f"{case.name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")

    with saves.documents(monkeypatch) if request.param == typed_storage.JSON_V1 else nullcontext():
        asyncio.run(run())
    with closing(sqlite3.connect(path)) as conn:
        assert conn.execute("SELECT DISTINCT encoding FROM collections").fetchall() == [(request.param,)]
    return held


def _given(after: Path, terminal: dict[str, Any] | None) -> dict[str, Any]:
    """The clock and the ids of the save. A revision drew its own before the row did."""
    given = saves._given(after, terminal, None)  # noqa: SLF001
    if terminal is None or "added_fields" not in terminal["leaf_result"]:
        return given
    with closing(sqlite3.connect(after)) as conn:
        drawn = conn.execute(
            "SELECT t.transition_id||'00000000',replace(q.basis_id,'-',''),json_extract(p.install_json,'$.token') FROM txns t "
            "JOIN query_cursor_state q USING(collection_id) JOIN projection_state p ON p.collection_id=t.collection_id "
            "AND p.kind='manifest' WHERE t.request_id=?||':fields'", (terminal["request_id"],)).fetchone()
    # The page's token comes last: the engine takes the last id for it, after any that no row of the two needed.
    transition, basis, token = drawn
    return {**given, "ids": [transition, basis, *given["ids"], *(f"{spare:032x}" for spare in range(1, 4)), token]}


def _without_an_index(served: Path, name: str, of: str) -> None:
    """The case ``of`` as the case ``name``, on a store from before a plan had an index of the items that name another. Python
    then builds one with the revision."""
    saves._again(served, name, of)  # noqa: SLF001
    with closing(sqlite3.connect(served / f"{name}.sqlite")) as conn:
        found = "SELECT collection_id,generation,plan_json FROM query_projection_mappings WHERE state='ready'"
        for collection_id, generation, plan_json in conn.execute(found).fetchall():
            bare = json.dumps({**json.loads(plan_json), "fields": {}, "indexes": [], "paths": {}}, sort_keys=True, separators=(",", ":"))
            digest = hashlib.sha256(bare.encode()).hexdigest()
            conn.execute("UPDATE query_projection_mappings SET plan_json=?,plan_hash=? WHERE collection_id=? AND generation=?",
                         (bare, digest, collection_id, generation))
            conn.execute("UPDATE collections SET query_plan_hash=? WHERE collection_id=?", (digest, collection_id))
        conn.commit()


def _made(served: Path, name: str) -> Any:
    return json.loads((served / f"{name}.made").read_text(encoding="utf-8"))


#: What another writer changes between the decision and the commit, beside what `OVERTAKEN` has.
MOVED = {
    **OVERTAKEN,
    "page": "UPDATE projection_state SET state='pending' WHERE kind='manifest'",
    "another_page": "UPDATE projection_state SET install_json='{}' WHERE kind='manifest'",
    # None of these moves a counter by which the engine learns that its plan is old. Python judges a kept row by the new
    # field and may refuse the field for it, and then refuses every later one too.
    "a_kept_row": "INSERT INTO held_candidates(held_id,collection_id,kind) "
                  "SELECT 'refused '||collection_id,collection_id,'write-refusal' FROM collections",
    "other_links": "UPDATE store_meta SET value='0:'||value WHERE key LIKE 'sensitivity_links:%'",
    # Python reads the classes of such a page again after a new field.
    "a_page_without_a_known_class": "INSERT OR IGNORE INTO sensitivity_items(key) SELECT manifest_path FROM collections; "
                                    "INSERT INTO sensitivity_support(item_id,class,basis) SELECT item_id,'?unknown','own' "
                                    "FROM sensitivity_items WHERE key IN (SELECT manifest_path FROM collections)",
    "another_head": "UPDATE store_meta SET value='0' WHERE key='store_head_hash'",
    "unproven": "UPDATE collections SET verified_through_txn=created_txn",
}
#: What the engine says of a change in `MOVED`, where that is not "conflict".
TOLD = {"other_links": "store_error", "another_head": "store_error", "unproven": "collection_shape"}


def test_a_save_that_adds_fields_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a wrong byte in any row of the two transactions, in the new manifest and in the digest of its page, one of
    the two without the other, and a call that the engine would commit although Python refuses it or saves it otherwise."""
    before = {}
    for name, moved in MOVED.items():
        saves._again(served, f"moved_{name}", "two_fields", between=moved)  # noqa: SLF001
        with closing(sqlite3.connect(served / f"moved_{name}.sqlite")) as conn:
            conn.executescript(f"BEGIN; {moved};")
            before[name] = {table: sorted(repr(row) for row in conn.execute(f'SELECT * FROM "{table}"'))  # noqa: S608
                            for table in tables(served / f"moved_{name}.sqlite")}
            conn.rollback()
    kept = saves._again(served, "asked_first", "two_fields")  # noqa: SLF001
    kept["state"]["fields"]["automatic"] = False
    (served / "asked_first.json").write_text(json.dumps(kept), encoding="utf-8")
    for name, order in (("no_order", None), ("another_order", ["vessel", "crew"])):
        kept = saves._again(served, name, "two_fields")  # noqa: SLF001
        kept["state"].pop("fields_in_order")
        kept["state"] |= {} if order is None else {"fields_in_order": order}
        (served / f"{name}.json").write_text(json.dumps(kept), encoding="utf-8")
    saves._again(served, "written_page", "two_fields")  # noqa: SLF001
    page = served / "written_page.files" / WORKS
    page.write_bytes(page.read_bytes() + b"I asked Ines.\n")
    saves._again(served, "unknown_page", "two_fields")  # noqa: SLF001
    with closing(sqlite3.connect(served / "unknown_page.sqlite")) as conn:
        conn.executescript(MOVED["a_page_without_a_known_class"])
    _without_an_index(served, "an_older_index", "both_window_fields")
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603

    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    for name in MOVED:
        assert _made(served, f"moved_{name}") == {"refused": TOLD.get(name, "conflict")}, name
        assert tables(served / f"moved_{name}.sqlite") == before[name], name
    for name in ("asked_first", "written_page", "no_order", "another_order"):
        assert _made(served, name) == {"refused": "args_unported"}, name
    for name in ("unknown_page", "an_older_index"):
        assert _made(served, name) == {"refused": "collection_shape"}, name

    # What the cases are for: most of the saves that are equal made two transactions, and a few had one to make.
    leaves = {case.name: _made(served, case.name)["terminal"]["leaf_result"] for case in CASES if case.reason is None}
    added = {name: leaf["added_fields"] for name, leaf in leaves.items() if "added_fields" in leaf}
    # As text, since the order counts too.
    assert json.dumps(added) == json.dumps({
        "one_field": {"draught": "string"}, "two_fields": {"mean_low": "number", "seen on": "date"},
        "three_fields": {"mast": "string", "wharf": "string", "anchor": "number"},
        "two_fields_as_the_row_has_them": {"stern": "string", "bow": "string"},
        "a_number_and_a_flag": {"tally": "number", "sold": "boolean"}, "no_plain_date": {"week": "string"},
        "a_field_of_an_edit": {"pilot": "string"}, "a_text_and_a_flag": {"copied": "boolean", "copy_of": "string"},
        "a_field_at_a_past_time": {"depth": "number"},
        "one_that_exists_and_one_new": {"keel": "boolean"}, "comments_and_a_view": {"draught": "string"},
        "comments_and_a_view_again": {"seen": "date"}, "fields_at_the_end": {"draught": "number"},
        "a_random_key": {"draught": "string"}, "a_key_of_three_parts": {"keel": "string"},
        "beside_a_child_table": {"keel": "string"}, "a_child_table_and_a_field": {"mast": "number"}, "back_with_a_field": {"keel": "boolean"},
        "both_window_fields": ["window_start", "window_end"], "an_end_alone": ["window_start"],
        "a_start_beside_other_dates": ["window_start"],
        **{f"named_{name}": {name: "string"} for name in ("title", "updated", "evermatter_id", "tags", "projects")},
        "a_start_alone": ["window_start", "window_end"],
    })
    with closing(sqlite3.connect(served / "a_second_save.sqlite")) as conn:
        ((encoding,),) = conn.execute("SELECT DISTINCT encoding FROM collections")
        (table,) = [name for (name,) in conn.execute(
            "SELECT name FROM sqlite_schema WHERE type='table' AND name LIKE 'cq~_%' ESCAPE '~' "
            "AND name LIKE '%000000000001%'")]
        if encoding == typed_storage.JSON_V1:
            kept = conn.execute("SELECT values_json FROM items WHERE values_json LIKE '%shallow%'").fetchall()
            assert kept == [('{"crew":3,"draught":"shallow","vessel":"Heron"}',)]
        else:
            assert ('{"draught":"shallow"}',) in conn.execute(f'SELECT r FROM "{table}"').fetchall()  # noqa: S608
    with closing(sqlite3.connect(served / "an_end_alone.sqlite")) as conn:
        half = "00000000-0000-4000-8000-0000000000e7"
        assert conn.execute("SELECT ready FROM item_date_state WHERE collection_id=?", (half,)).fetchone() == (0,)


def test_a_door_states_the_setting_of_the_owner(monkeypatch):
    """Catches a field that the engine adds although the owner asked to confirm each one."""
    kept = envelope.active()
    for setting, is_automatic in (("silent", True), ("suggest", False), ("off", False)):
        monkeypatch.setattr(envelope, "active", lambda setting=setting: {**kept, "proactive_capture": setting})
        assert save_state_fields.state()["automatic"] is is_automatic, setting


#: One wrong row of the revision for each thing that the engine rebuilds from the store before the row goes on from it.
FAULTS = {
    "event": ("txns", "why='Another reason.'", f"txn_id={NEW}"),
    "manifest": ("collection_manifests", "manifest_text=manifest_text||' '", f"txn_id={NEW}"),
    "hash": ("collection_manifests", "manifest_hash='0'", f"txn_id={NEW}"),
    "link": ("txns", "store_head_hash='0'", f"txn_id={NEW}"),
    "collection": ("collections", "audit_head='0'", f"updated_txn={NEW}"),
}


def test_a_revision_that_stored_a_wrong_row_leaves_nothing(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a revision that Python's verifier refuses for ever, and one that stays although the save refuses. Catches
    a store that Python cannot go on from once the engine added a field."""
    (tmp_path / "journal").mkdir()

    def is_quiet() -> bool:
        with closing(sqlite3.connect(store[0])) as conn:
            return conn.execute("SELECT NOT EXISTS(SELECT 1 FROM projection_state WHERE state!='current')").fetchone() == (1,)

    def saved(ask: Callable[..., save_protocol.SaveReply], vessel: str, field: str) -> save_protocol.SaveReply:
        assert grant() is None
        args = {"collection": "Harbor works", "why": HARBOR_WHY, "item": {"vessel": vessel, field: "deep"}, "options": new(field)}
        with capabilities.active_surface(PUBLIC):
            state = save_state_records.state(vault_root, plans=False, call=args)
        return ask(vault_root, client, store, "add_record", args, state=state)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, HARBOR, [{"vessel": "Heron", "crew": 1}])
            await asyncio.to_thread(saves.until, is_quiet, 60)
            for name, fault in FAULTS.items():
                with saves.wrong(store[0], fault):
                    kept = tables(store[0])
                    reply = await asyncio.to_thread(saved, saves.asked, "Brent", "draught")
                    assert (reply.status, reply.reason) == (save_protocol.REFUSED, "store_error"), name
                    assert tables(store[0]) == kept, name
            reply = await asyncio.to_thread(saved, saves.asked, "Brent", "draught")
            assert reply.status == save_protocol.SAVED, reply
            assert reply.terminal["leaf_result"]["added_fields"] == {"draught": "string"}
            # Python edits the row and adds a field of its own, and reads what both wrote.
            row = await row_id(server, "Harbor works", "Brent")
            await call(server, "edit_record", {"collection": "Harbor works", "why": HARBOR_WHY, "record": row,
                                               "changes": {"keel": "oak"}, "options": new("keel")})
            rows = (await call(server, "query_records", {"collection": "Harbor works"}))["rows"]
            assert [(each["draught"], each["keel"]) for each in rows if each["vessel"] == "Brent"] == [("deep", "oak")]

    asyncio.run(run())
