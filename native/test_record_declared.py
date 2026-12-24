"""The engine makes a collection from its caller's manifest as Python does: the same rows, tables, answer and marker.

Each call goes to the write door of a Python server on a store-mode vault, in each layout. The store and the vault are
copied as the create finds them, and the store again as its commit leaves it, before Python publishes the new marker. The
engine then saves the same call on the first copy with the clock and the ids that Python's rows show
(`src/record/founded.rs`). The last tests run the shipped service, where the engine commits and Python goes on from it.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_declared.py``. It needs what
`native/test_record_saves.py` needs.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import pickle
import shutil
import sqlite3
import subprocess
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import closing, suppress
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from read_door_service import Service
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import CID, LINKS, PILOTS, PUBLIC, WORKS, collection
from test_read_door_service import store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_create import MARRED, engine_ran, schema
from test_record_saves import VESSELS, Case, difference, pages  # noqa: F401
from test_save_route import ON, open_every_command
from write_conformance import cli
from write_conformance import served as served_saves

from evermatter import (
    __version__,
    capabilities,
    init,
    kbdir,
    public_surface,
    save_route,
    save_state_records,
    writer_lease,
)
from evermatter import server as server_module
from evermatter.collection_store import admission, authority, chain, connection, history

pytestmark = pytest.mark.timeout(900)

DRIVER = "record::founded::proof::save_the_captures"
WHY = "An invented register."
LAYOUTS = ("nested", "root")
#: The parts of a call and of a manifest that stand for the managed folder of the layout.
AT = "@/"


def ident(number: int) -> str:
    return f"0000abcd-0000-4000-8000-{number:012x}"


def manifest(
    title: str, fields: str, key: str, /, *, id: str | None = None, profile: str = "records", source: str = "Items",
    more: str = "", body: str = "", strategy: str = "sqlite", mode: str = "view_mode: summary\n",
) -> str:
    """The text of a manifest. ``fields`` are lines without their indent."""
    lines = "".join(f"    {line}\n" for line in fields.strip("\n").split("\n"))
    named = f"evermatter_id: {id}\n" if id is not None else ""
    return (f"---\ntype: collection\n{named}title: {title}\nsemantic_profile: {profile}\ncollection_version: 1\n"
            f"schema_version: 1\nlifecycle: active\n{mode}storage:\n  strategy: {strategy}\n  source: {source}\n"
            f"  format_version: 1\nitem_schema:\n  natural_key: {key}\n  fields:\n{lines}{more}---\n{body}")


def create(name: str, folder: str, text: str, reason: str | None = None, /, *, family: str = "records",
           **args: Any) -> Case:
    layer = {"records": "Records", "plans": "Planning"}[family]
    path = args.pop("path", f"{AT}{layer}/{folder}/_collection.md")
    return Case(name, "change_records", {"operation": f"{family}.create", "arguments": {
        "manifest_path": path, "manifest_text": text, "why": WHY, **args}}, reason)


TOOL = "tool: {type: string, required: true}"
SCALARS = """
tool: {type: string, required: true}
mass: {type: number}
bought: {type: date}
lent: {type: boolean}
"""

#: One field of each type, and one inside another.
TYPES = """
zone: {type: string, required: true, description: "Où, exactly"}
shelf: {type: integer}
mass: {type: number}
lent: {type: boolean}
bought: {type: date}
seen: {type: datetime, offset: seen_at}
seen_at: {type: string, depends_on: [seen]}
wear: {type: enum, enum: [new, worn, "no", "1"]}
page: {type: link, link_kind: page}
marks: {type: array, items: {type: string}}
parts: {type: array, items: {type: object, properties: {part: {type: string, required: true}, count: {type: integer}}}}
box: {type: object, properties: {height: {type: number}, inner: {type: object, properties: {colour: {type: string}}}}}
"""
BOOKS = """
title: {type: string, required: true}
shelf: {type: string, required: true}
printed: {type: date, required: true}
pages: {type: integer}
"""
DATES = """
plant: {type: string, required: true}
sown: {type: date}
picked: {type: date}
water: {type: datetime}
state: {type: enum, enum: [growing, gone]}
bed: {type: link}
asker: {type: string}
weight: {type: number}
later: {type: date}
"""
RELATED = """
topic: {type: string, required: true}
source: {type: link, relation: cites}
basis: {type: array, items: {type: link, relation: derived_from}}
Also: {type: link, relation: links_to}
"""
WRITTEN = """---
# A register that somebody wrote by hand.
type: collection
title: 'Quay: the "old" one'   # quoted
description: >-
  A folded text
  of two lines.
tags: [Harbour, quay, HARBOUR]
projects:
- Piers
- alpha
semantic_profile: records
collection_version: 1
schema_version: 3
lifecycle: active
view_mode: "summary"
storage: {strategy: sqlite, source: Rows, format_version: 1}
item_schema:
  # the key
  natural_key:
  - 'berth'
  fields:
    berth:
      type: string
      required: true
      description: |
        Its number
        on the quay.
    'depth (m)': {type: number}   # at low tide
---

# Quay

Text of the page, with `---` in it.
"""
CORE = ["horizon", "kind", "status", "lifecycle", "priority", "commitment", "health"]
FULL_PLAN = "title: {type: string, required: true}\n" + "\n".join(f"{name}: {{type: string}}" for name in CORE)


def counted(number: int) -> str:
    """The lines of a manifest with ``number`` fields, the key among them."""
    return "tool: {type: string, required: true}\n" + "\n".join(f"f{at}: {{type: string}}" for at in range(number - 1, 0, -1))


def references(to: str, more: str = "") -> str:
    return f"references: {{collection: {to}{more}}}"


CASES = [
    # Each of the first cases has its fields out of alphabetical order, since the store keeps them sorted.
    create("one_field", "Tools", manifest("Tools", TOOL, "[tool]", id=ident(1))),
    create("scalars", "Tool shed", manifest("Tool shed", SCALARS, "[tool]", id=ident(2)), scaffold=True),
    create("no_scaffold", "Tool loans", manifest("Tool loans", SCALARS, "[tool]", id=ident(3)), scaffold=False),
    create("without_an_id", "Beds", manifest("Beds", SCALARS, "[tool]", body="\nThe beds.\n")),
    create("as_somebody_writes", "Quay", WRITTEN),
    create("without_a_mode", "Saws", manifest("Saws", TOOL, "[tool]", mode="")),
    create("each_type", "Boxes", manifest("Boxes", TYPES, "[zone]", id=ident(5))),
    create("a_key_of_two", "Books", manifest("Books", BOOKS, "[title, shelf]", id=ident(6))),
    create("a_key_of_three", "Prints", manifest("Prints", BOOKS, "[shelf, title, printed]")),
    create("one_mask", "Drawer", manifest("Drawer", counted(63), "[tool]")),
    create("two_masks", "Chest", manifest("Chest", counted(64), "[tool]")),
    create("all_fields", "Cabinet", manifest("Cabinet", counted(128), "[tool]")),
    create("dated", "Garden", manifest(
        "Garden", DATES, "[plant]", more="dated: {starts: sown, ends: picked, due: water, state: state, closed_states: [gone]}\n")),
    create("with_a_subject", "Harvest", manifest(
        "Harvest", DATES, "[plant]", more="subject: {field: bed, measure: weight, state: state, order: sown, show: [plant], recent: 2}\n")),
    create("followed", "Seedlings", manifest(
        "Seedlings", DATES, "[plant]", more="follow_up: {owner: asker, deferred_until: later}\n")),
    create("related", "Topics", manifest("Topics", RELATED, "[topic]")),
    create("refers_to_one", "Repairs", manifest("Repairs", f"""
yard: {{type: string, required: true}}
vessel: {{type: string, {references(CID)}}}
others: {{type: array, items: {{type: string}}, {references(CID)}}}
crews: {{type: array, items: {{type: object, properties: {{who: {{type: string}}, ship: {{type: string, {references(CID)}}}}}}}}}
""", "[yard]")),
    create("refers_to_two", "Loans", manifest("Loans", f"""
who: {{type: string, required: true}}
book: {{type: string, {references(ident(6), ", key: {title: book, shelf: rack}")}}}
rack: {{type: string}}
""", "[who]")),
    create("a_recipe_that_a_summary_ignores", "Pots", manifest(
        "Pots", SCALARS, "[tool]", more="item_presentation: {version: 1, title: tool, summary: [mass]}\n")),
    create("a_title_in_other_letters", "Εργαλεία του κήπου", manifest("Εργαλεία του κήπου — «δύο»", "όνομα: {type: string, required: true}", "[όνομα]")),
    create("an_accent", "Outils à main/Été", manifest("Outils", TOOL, "[tool]")),
    create("a_place_from_the_vault", "Attic", manifest("Attic", TOOL, "[tool]", source=f"{AT}Records/Attic/Kept rows")),
    create("a_place_below", "Cellar", manifest("Cellar", TOOL, "[tool]", source="Kept/Rows")),
    create("a_title_that_is_taken", "Tools again", manifest("Tools", TOOL, "[tool]")),
    create("automatic", "Pencils", manifest("Pencils", SCALARS, "[tool]", mode=""), automatic=True),
    create("not_automatic", "Pens", manifest("Pens", SCALARS, "[tool]"), automatic=False),
    create("no_core_field", "Workshop", manifest("Workshop", "code: {type: string, required: true}", "[code]", id=ident(4),
                                               profile="planning"), family="plans"),
    create("some_core_fields", "Shed plan", manifest("Shed plan", """
title: {type: string, required: true}
results: {type: array, items: {type: link}}
horizon: {type: string}
""", "[title]", profile="planning", body="\nWhy.\n"), family="plans"),
    create("all_core_fields", "Garden plan", manifest("Garden plan  # by hand", FULL_PLAN, "[title]", profile="planning"),
           family="plans"),
    create("a_plan_as_it_is", "Fence plan", manifest("Fence plan", FULL_PLAN, "[title]", profile="planning"), family="plans",
           scaffold=False),
    create("a_plan_with_dates", "Roof plan", manifest("Roof plan", FULL_PLAN + """
window_start: {type: date}
window_end: {type: date}
due: {type: date}
asked: {type: string}
""", "[title]", profile="planning", more="dated: {due: due}\nfollow_up: {owner: asked, vault_owner_default: true}\n"),
           family="plans"),
    # Python makes these, and says what is wrong with those that nobody can make.
    # A rule of the type follows these two fields, so each has an index that nobody declared, and other tables.
    create("a_plan_with_a_parent", "Pond plan", manifest(
        "Pond plan", FULL_PLAN + "\narea: {type: string}\nparent: {type: string}", "[title]", profile="planning"),
        "args_unported", family="plans"),
    create("a_core_field_that_differs", "Wall plan", manifest(
        "Wall plan", FULL_PLAN.replace("kind: {type: string}", "kind: {type: integer}"), "[title]", profile="planning"),
        "args_unported", family="plans"),
    create("a_plan_without_a_core_field", "Gate plan", manifest(
        "Gate plan", "title: {type: string, required: true}", "[title]", profile="planning"), "args_unported", family="plans",
        scaffold=False),
    create("a_plan_among_the_records", "Path plan", manifest("Path plan", FULL_PLAN, "[title]", profile="planning"),
           "args_unported"),
    create("no_key", "Jars", manifest("Jars", TOOL, "[]"), "args_unported"),
    create("too_many_fields", "Crates", manifest("Crates", counted(129), "[tool]"), "args_unported"),
    create("too_many_unasked", "Nails", manifest("Nails", counted(25), "[tool]", mode=""), "args_unported", automatic=True),
    create("a_view", "Screws", manifest("Screws", TOOL, "[tool]", more="views:\n  All:\n    query: {columns: [tool]}\n"),
           "collection_shape"),
    create("a_unit", "Weights", manifest("Weights", "tool: {type: string}\nmass: {type: number, unit: gram}", "[tool]"),
           "collection_shape"),
    create("pages_of_rows", "Planes", manifest("Planes", TOOL, "[tool]", mode="view_mode: items\n"), "args_unported"),
    create("in_files", "Files", manifest("Files", TOOL, "[tool]", strategy="markdown-items"), "collection_shape"),
    create("a_relation_that_no_link_has", "Notes", manifest(
        "Notes", "topic: {type: string}\nsource: {type: link, relation: gone_with}", "[topic]"), "args_unported"),
    create("refers_to_none", "Lost", manifest("Lost", f"yard: {{type: string, {references(ident(99))}}}", "[yard]"),
           "args_unported"),
    create("refers_with_a_key_to_one", "Moved", manifest(
        "Moved", f"yard: {{type: string, {references(CID, ', key: {vessel: yard}')}}}", "[yard]"), "args_unported"),
    create("refers_to_half_a_key", "Halved", manifest(
        "Halved", f"yard: {{type: string, {references(ident(6), ', key: {title: yard}')}}}", "[yard]"), "args_unported"),
    create("refers_to_two_without_a_key", "Torn", manifest(
        "Torn", f"yard: {{type: string, {references(ident(6))}}}", "[yard]"), "args_unported"),
    create("a_path_that_is_taken", "Tools", manifest("Tools", TOOL, "[tool]"), "path_held"),
    create("a_path_in_another_case", "TOOLS", manifest("Tools", TOOL, "[tool]"), "case_twin"),
    create("a_path_in_other_letters", "Re\u0301serve", manifest("Tools", TOOL, "[tool]"), "args_unported"),
    create("a_leaf_in_another_case", "", manifest("Tools", TOOL, "[tool]"), "args_unported",
           path=f"{AT}Records/Hooks/_collection.MD"),
    create("an_id_that_is_taken", "Other tools", manifest("Tools", TOOL, "[tool]", id=ident(1)), "args_unported"),
    create("among_the_rows_of_another", "Tools/Items/More", manifest("Tools", TOOL, "[tool]"), "path_held"),
    create("above_another", "Outils à main", manifest("Tools", TOOL, "[tool]"), "path_held"),
    create("a_folder_that_is_there", "Old charts", manifest("Old charts", TOOL, "[tool]"), "path_held"),
    create("a_folder_in_another_case", "old Charts", manifest("Old charts", TOOL, "[tool]"), "case_twin"),
    create("a_link_on_the_way", "Linked/New", manifest("New", TOOL, "[tool]"), "args_unported"),
]

#: What stands in the header of the case ``scalars`` when the engine must not take it, whatever Python says of it.
HEADERS = {
    "an_anchor": ("title: Tool shed", "title: &name Tool shed"), "an_alias": ("title: Tool shed", "title: *name"),
    "a_tag": ("title: Tool shed", "title: !!str Tool shed"), "a_key_twice": ("lifecycle: active\n", "lifecycle: active\nlifecycle: active\n"),
    "a_merge_key": ("lifecycle: active\n", "lifecycle: active\n<<: {title: Other}\n"), "a_tab": ("lifecycle: active", "lifecycle:\tactive"),
    "a_mark_of_order": ("---\ntype", "\ufeff---\ntype"), "lines_of_another_system": ("\n", "\r\n"),
    "a_date_for_a_title": ("title: Tool shed", "title: 2026-01-02"), "a_number_for_a_title": ("title: Tool shed", "title: 0x1F"),
    "a_version_that_is_no_number": ("schema_version: 1", "schema_version: '1'"),
    "an_odd_version": ("schema_version: 1", "schema_version: 1_0.0"), "another_version": ("collection_version: 1", "collection_version: 2"),
    "a_key_that_python_reads": ("lifecycle: active\n", "lifecycle: active\nregistry_scope: private\n"),
    "a_class": ("lifecycle: active\n", "lifecycle: active\nsensitivity: [private]\n"),
    "a_policy_part": ("lifecycle: active\n", "lifecycle: active\ngovernance: {}\n"),
    "a_saved_query": ("lifecycle: active\n", "lifecycle: active\nsql_views: {}\n"),
    "a_derived_store": ("lifecycle: active\n", "lifecycle: active\nderived: true\n"),
    "another_strategy": ("strategy: sqlite", "strategy: dataset"), "another_mode": ("view_mode: summary", "view_mode: log"),
    "an_empty_key": ("[tool]", "[]"), "a_key_of_no_field": ("[tool]", "[gone]"), "a_key_named_twice": ("[tool]", "[tool, tool]"),
    "another_part_of_the_schema": ("  natural_key", "  units: []\n  natural_key"),
    "a_type_that_is_not": ("{type: date}", "{type: day}"), "another_place": ("source: Items", "source: ../Items"),
    "two_ids": ("lifecycle: active\n", f"lifecycle: active\nexomem_id: {ident(2)}\n"),
    "dates_of_no_field": ("---\n", "dated: {starts: gone}\n---\n"),
}
#: The names of those that are refused for another reason than the shape of the collection.
UNPORTED = {"two_ids"}


def retold(text: str, name: str) -> str:
    old, new = HEADERS[name]
    if name == "dates_of_no_field":
        return text.removesuffix(old) + new
    assert old in text, name
    return text.replace(old, new) if name == "lines_of_another_system" else text.replace(old, new, 1)


#: Another writer between the plan and the commit of the case ``scalars``.
TAKEN = ("PRAGMA foreign_keys=OFF; INSERT INTO collections(collection_id,type_name,type_version,manifest_path,source_path,layout,manifest_version,"
         "generation,audit_head,audit_reader_version,created_txn,updated_txn,query_plan_hash,encoding,view_mode,derived,"
         "item_key_scheme) SELECT {id},type_name,type_version,{path},{source},layout,manifest_version,generation,audit_head,"
         "audit_reader_version,created_txn,updated_txn,query_plan_hash,encoding,view_mode,derived,item_key_scheme "
         f"FROM collections WHERE collection_id='{CID}'; PRAGMA foreign_keys=ON")


def altered(kept: dict[str, dict[str, Any]], held: Path) -> dict[str, tuple[str, dict[str, Any], str]]:
    """Calls that begin as a case did, by name: the case, the call as it is now, and why the engine gives it back."""
    found: dict[str, tuple[str, dict[str, Any], str]] = {}

    def add(name: str, reason: str, base: str = "scalars", **parts: Any) -> dict[str, Any]:
        call = json.loads(json.dumps(kept[base]))
        call.update(parts)
        found[name] = (base, call, reason)
        return call

    for name in HEADERS:
        call = add(name, "args_unported" if name in UNPORTED else "collection_shape")
        given = call["args"]["arguments"]
        given["manifest_text"] = retold(given["manifest_text"], name)
    path = kept["scalars"]["args"]["arguments"]["manifest_path"]
    folder = path.rsplit("/", 1)[0]

    def taken(id: str = "'x'", at: str = "'x'", source: str = "'x'") -> str:
        return TAKEN.format(id=id, path=at, source=source)

    # Another writer came first.
    add("the_id_is_taken_meanwhile", "conflict", between=taken(id=f"'{ident(2)}'"))
    add("the_path_is_taken_meanwhile", "conflict", between=taken(at=f"'{path}'"))
    add("the_path_in_another_case_meanwhile", "conflict", between=taken(at=f"'{path.upper()}'"))
    add("the_place_is_taken_meanwhile", "conflict", between=taken(source=f"'{folder}/Items'"))
    add("another_create_meanwhile", "conflict", between="INSERT INTO store_meta(key,value) VALUES('pending_collection_create','{}')")
    add("the_folder_is_made_meanwhile", "conflict", folder_between=str(held / "the_folder_is_made_meanwhile.files" / folder))
    add("another_spelling_of_the_folder_meanwhile", "conflict",
        folder_between=str(held / "another_spelling_of_the_folder_meanwhile.files" / folder.replace("Tool shed", "tool SHED")))
    add("a_type_that_changes_meanwhile", "conflict", between="UPDATE collection_types SET builtin=0")
    add("a_target_that_goes_meanwhile", "conflict", "refers_to_one", between=(
        "DROP TRIGGER collection_manifests_append_only_update; UPDATE collection_manifests SET "
        f"natural_key_json='[\"vessel\",\"crew\"]' WHERE collection_id='{CID}'"))
    # A value of the store that is not what the transaction says. Python's verifier would refuse the chain for ever.
    for name, change in MARRED.items():
        add(name, "store_error", between=change)
    # The state says that this vault is Python's.
    add("no_state", "store_closed")["state"].update(create=None)
    add("no_word_of_the_manifest", "args_unported")["state"].update(declared=None)
    del add("a_state_of_an_older_worker", "store_closed")["state"]["declared"]
    add("a_policy", "governance")["state"]["records"].update(policy_empty=False)
    add("a_retired_page", "name_unresolved")["state"]["records"].update(tombstones=["a"])
    add("another_profile", "collection_shape")["state"]["declared"].update(profile="planning")
    add("a_warned_heir", "collection_shape")["state"]["declared"].update(heirs=[["tool", "cites"]])
    add("a_page_elsewhere", "collection_shape")["state"]["declared"].update(pages=["Knowledge Base/index.md"])
    add("a_text_that_was_not_asked_for", "collection_shape", "no_core_field")["state"]["declared"].update(
        text=["".join(kept["no_core_field"]["state"]["declared"]["text"]).replace("title: Workshop", "title: Other")])
    add("another_marker", "store_closed")["state"]["create"]["marker"].update(text="{}")
    # The arguments of a call that Python answers.
    for name, more in {
        "an_argument_that_is_new": {"registry_scope": "private"}, "a_reason_of_two_lines": {"why": "One.\nTwo."},
        "no_reason": {"why": " "}, "a_path_with_a_step": {"manifest_path": path.replace("/Tool shed/", "/./Tool shed/")},
        "a_path_outside": {"manifest_path": "Tool shed/_collection.md"},
        "a_path_of_another_layer": {"manifest_path": path.replace("Records", "Planning")},
        "a_path_with_a_letter_in_two_parts": {"manifest_path": path.replace("Tool", "To\u0301ol")},
    }.items():
        add(name, "args_unported")["args"]["arguments"].update(more)
    add("a_plan_that_nobody_asked_for", "args_unported", "all_core_fields")["args"]["arguments"].update(automatic=True)
    # The daily bound, and the owner's setting.
    made = _automatic(held / "automatic.before")
    for name, bound, before, reason in (
        ("the_last_of_the_day", made + 1, None, ""), ("one_more_than_a_day_has", made, None, "args_unported"),
        ("one_more_meanwhile", made + 1, AUTOMATIC, "conflict"),
    ):
        add(name, reason, "automatic", between=before)["state"]["create"]["bounds"].update(creates=bound)
    add("not_unasked", "args_unported", "automatic")["state"]["create"].update(is_silent=False)
    # A call that was served before, with the same arguments and with others.
    with closing(sqlite3.connect(held / "each_type.before")) as conn:
        served = [row for (row,) in conn.execute("SELECT request_id FROM txns WHERE collection_id=?", (ident(2),))]
    add("a_repeated_request", "args_unported", "each_type")["given"].update(request_id=served[0])
    return found


#: Say of the transaction that made the first collection that nobody asked for it, today.
AUTOMATIC = ("DROP TRIGGER IF EXISTS txns_append_only_update; UPDATE txns SET committed_at='2099-01-01T00:00:00Z',"
             "receipt_json=json_set(receipt_json,'$.automatic',json('true')) WHERE txn_id=1")


def _automatic(store: Path) -> int:
    with closing(sqlite3.connect(store)) as conn:
        return conn.execute("SELECT COUNT(*) FROM txns WHERE json_extract(receipt_json,'$.automatic')=1").fetchone()[0]


def placed(value: Any, below: str) -> Any:
    """``value`` with the managed folder of the layout in place of its sign."""
    return json.loads(json.dumps(value).replace(AT, below))


@pytest.fixture(params=LAYOUTS)
def layout(request, monkeypatch) -> str:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    return request.param


@pytest.fixture
def served(layout, vault_root, tmp_path, monkeypatch):  # noqa: F811
    """What Python did for each case, in the folder that it gives the engine."""
    held = tmp_path / "saves"
    held.mkdir()
    now: dict[str, Any] = {}
    unmade: list[tuple[str, str]] = []
    store, below = connection.store_path(vault_root), kbdir.managed_join("")
    preparing, finishing = admission._prepare_new, admission._finish_routine  # noqa: SLF001
    terminal = writer_lease.committed_terminal

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            with closing(sqlite3.connect(held / name)) as copy:
                conn.backup(copy)

    def before() -> None:
        copied(f"{now['name']}.sqlite")
        shutil.copyfile(held / f"{now['name']}.sqlite", held / f"{now['name']}.before")
        files = held / f"{now['name']}.files"
        shutil.rmtree(files, ignore_errors=True)
        with suppress(shutil.Error):  # A temporary file of the projector is gone before its turn.
            shutil.copytree(vault_root, files, symlinks=True)

    def prepare(*args: Any, **named: Any) -> Any:
        if "name" in now:
            before()
        return preparing(*args, **named)

    def finish(*args: Any, **named: Any) -> Any:
        if "name" in now:
            copied(f"{now['name']}.after")
        return finishing(*args, **named)

    def answering(*args: Any, **named: Any) -> Any:
        made = terminal(*args, **named)
        if "name" in now:
            now["terminal"] = json.loads(json.dumps(made))
        return made

    monkeypatch.setattr(admission, "_prepare_new", prepare)
    monkeypatch.setattr(admission, "_finish_routine", finish)
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS.replace("Knowledge Base/", below), VESSELS, [{"vessel": "Heron", "crew": 1}])
            await collection(server, PILOTS.replace("Knowledge Base/", below), LINKS, [])
            (vault_root / below / "Records" / "Old charts").mkdir(parents=True)
            (vault_root / below / "Records" / "Linked").symlink_to(vault_root / below / "Records" / "Old charts")
            for case in CASES:
                args = placed(case.args, below)
                for _ in range(4):
                    with capabilities.active_surface(PUBLIC):
                        state = await asyncio.to_thread(
                            save_state_records.state, vault_root, plans=args["operation"].startswith("plans."), call=args)
                    now.update(name=case.name)
                    before()
                    result = await server.call_tool(public_surface.DOORS["write"], args, raise_on_error=False)
                    # The store thread may still be at work on the create before, and Python then takes none.
                    if case.reason is not None or "terminal" in now:
                        break
                    now.clear()
                    await asyncio.sleep(0.5)
                if case.reason is None and "terminal" not in now:
                    unmade.append((case.name, result.structured_content["error"]["message"]))
                state["record"]["vault"] = str(held / f"{case.name}.files")
                if (after := held / f"{case.name}.after").exists():
                    # The marker that Python wrote is the one that the intent names, which the engine composes.
                    with closing(sqlite3.connect(after)) as conn:
                        (intent,) = conn.execute(
                            "SELECT value FROM store_meta WHERE key='pending_collection_create'").fetchone()
                    assert authority.marker_path(vault_root).read_text(encoding="utf-8") == json.loads(intent)["target_marker"]
                kept = {**now, "args": args, "state": state, "reply": result.structured_content}
                now.clear()
                kept["given"] = _given(
                    held / f"{case.name}.after", kept.get("terminal"), args["arguments"]["manifest_text"])
                (held / f"{case.name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")

    asyncio.run(run())
    assert not unmade, "Python itself made none of these"
    return held


def _given(after: Path, terminal: dict[str, Any] | None, manifest_text: str) -> dict[str, Any]:
    """The clock and the ids of the create, in the order in which the engine draws them. The token of the manifest's page
    comes last, because it goes when the page is written."""
    given = {"release": __version__, "audience": "owner", "surface": "mcp", "receipt_id": None, "idempotency_key": None,
             "request_id": "00000000-0000-4000-8000-0000000000aa", "ids": [f"{number:032x}" for number in range(1, 9)],
             "at_ns": 1_800_000_000 * 10**9, "day": "2027-01-15"}
    if terminal is None or not after.exists():
        return given
    with closing(sqlite3.connect(after)) as conn:
        transition, collection_id, committed = conn.execute(
            "SELECT transition_id,collection_id,committed_at FROM txns ORDER BY commit_seq DESC LIMIT 1").fetchone()
        (basis,) = conn.execute("SELECT basis_id FROM query_cursor_state WHERE collection_id=?", (collection_id,)).fetchone()
        (install,) = conn.execute(
            "SELECT install_json FROM projection_state WHERE collection_id=? AND kind='manifest'", (collection_id,)).fetchone()
    # Python draws an id for the collection only where its manifest names none.
    drawn = [] if collection_id in manifest_text else [collection_id.replace("-", "")]
    at = dt.datetime.fromisoformat(committed)
    return {**given, "request_id": terminal["request_id"], "receipt_id": terminal["receipt_id"],
            "at_ns": int(at.timestamp()) * 10**9, "day": at.date().isoformat(),
            "ids": [*drawn, f"{transition}{0:08x}", basis.replace("-", ""),
                    json.loads(install)["token"]]}


def compared(kept: dict[str, Any], case: Case, held: Path) -> str:
    """What the engine did otherwise than Python in this case, or nothing."""
    made = json.loads((held / f"{case.name}.made").read_text(encoding="utf-8"))
    if case.reason is not None or "refused" in made:
        return "" if made == {"refused": case.reason} else f"asked for {case.reason}: {json.dumps(made)[:300]}"
    python, ours = kept["terminal"], made["terminal"]
    ended, own = held / f"{case.name}.after", held / f"{case.name}.sqlite"
    lines = [difference(ended, own)]
    for one, two in ((schema(ended), schema(own)), (json.dumps(python), json.dumps(ours))):
        if one != two:
            lines += [f"python: {one}", f"engine: {two}"]
    with closing(sqlite3.connect(own)) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, python["leaf_result"]["collection_id"])
    return "\n".join(line for line in lines if line)


def test_a_create_stores_what_python_stores(served, binary):  # noqa: F811
    engine_ran(binary, DRIVER, served)
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text}" for name, text in found.items() if text)
    refused_alike(calls, served, binary)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_door_answers_and_goes_on_as_python_does(
    layout: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Catches a create after which Python shows, finishes or fills the collection otherwise than its own."""
    # The board makes its own environment. What the tests of this repository set for theirs would hide a vault's layout.
    kept = {served_saves.BINARY, "EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_MEDIA_EXTRACTION"}
    for name in [name for name in os.environ if name.startswith("EVERMATTER_") and name not in kept]:
        monkeypatch.delenv(name)
    out = tmp_path / "out"
    code = cli.main(["--candidate", "served", "--command", "declare_collection", "--layout", layout, "--out", str(out)])
    told = "\n".join(capsys.readouterr())
    assert (out / "conformance.json").exists(), told
    board = json.loads((out / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, []), told
    # The daily audit judges each of the six creates, and finds no fault in one.
    [audit] = board["audits"].values()
    judged = {command: found["rows"]["classes"] for command, found in audit["commands"].items() if found["rows"]["classes"]}
    assert (code, judged) == (0, {}), audit
    commits = board["layouts"][layout]["commits"]
    assert commits["core"] > 0
    steps = [step for file in out.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    creates = {step["at"][0].removeprefix("declare_collection/"): step["python_made"] for step in steps
               if step["tool"] == "manage_memory"}
    assert creates == {
        **dict.fromkeys(("one_field_of_each_kind", "without_an_id", "links", "meanwhile_row", "plan", "plan_with_core")),
        "place_that_is_held": "path_held"}


def refused_alike(calls: dict[str, dict[str, Any]], served: Path, binary: str) -> None:  # noqa: F811
    """The same calls once more, each with one thing that is otherwise, on the stores that Python found."""
    again = served.parent / "altered"
    again.mkdir()
    others = altered(calls, served)
    for name, (base, call, _reason) in others.items():
        shutil.copyfile(served / f"{base}.before", again / f"{name}.sqlite")
        shutil.copytree(served / f"{base}.files", again / f"{name}.files", symlinks=True)
        call["state"]["record"]["vault"] = str(again / f"{name}.files")
        if (made := call.get("folder_between")) is not None:
            call["folder_between"] = made.replace(str(served), str(again))
        (again / f"{name}.json").write_text(json.dumps(call, ensure_ascii=False), encoding="utf-8")
    engine_ran(binary, DRIVER, again)
    answers = {name: json.loads((again / f"{name}.made").read_text(encoding="utf-8")) for name in others}
    wrong = {name: answers[name] for name, (_, _, reason) in others.items()
             if (answers[name].get("refused", "") != reason if reason else "terminal" not in answers[name])}
    assert wrong == {}, json.dumps(wrong)
    # A save that goes back leaves nothing.
    for name, (base, call, reason) in others.items():
        if reason and "between" not in call:
            assert not difference(served / f"{base}.before", again / f"{name}.sqlite"), name


#: The next create of this worker cannot publish the store where it finds the file ``unpublished``.
UNPUBLISHED = """
import os
from pathlib import Path
from evermatter.collection_store import admission, connection

publish = admission._publish_current_epoch

def publishing(session, writer, token, **options):
    fault = Path(os.environ["EVERMATTER_LOG_DIR"]).with_name("unpublished")
    if "deadline" in options and fault.exists():
        fault.unlink()
        raise connection.busy("an invented reason")
    return publish(session, writer, token, **options)

admission._publish_current_epoch = publishing
"""


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with store_mode_service(tmp_path_factory.mktemp("declared"), built_engine) as found:
        open_every_command(found)
        packages = next((found.root / "release").glob("lib/python*/site-packages"))
        (packages / "declared_faults.py").write_text(UNPUBLISHED, encoding="utf-8")
        (packages / "z_declared_faults.pth").write_text(
            "import os; 'EVERMATTER_LOG_DIR' in os.environ and __import__('declared_faults')\n")
        found.running(**ON)
        found.owner = found.token()
        made: dict[str, Any] = {}

        def is_first_made() -> bool:
            """The first collection is Python's, since only then the store has a marker that names it. A busy machine makes
            the service answer later."""
            made.update(found.mcp("add_record", {
                "collection": "First shelf", "why": WHY, "new_collection": {"natural_key": ["tool"]}, "item": {"tool": "awl"},
            }, found.owner, key="first-shelf"))
            return "created_collection" in made

        found.until(is_first_made, 120)
        found.below = made["created_collection"]["manifest_path"].partition("Records/")[0]
        found.until(lambda: _declared(found, f"Trial {time.monotonic_ns()}")[1] == Counter(core=1), 120)
        yield found


def _made(service: Service) -> Counter[str]:
    """The creates of the core, and those of Python under each reason, that the worker counts."""
    made = Counter[str]()
    for entry in service.get("/metrics.json").json()["counters"]:
        if entry["name"] == save_route.SAVES_METRIC and entry["labels"]["command"] in ("change_records", "add_plan_item"):
            made[entry["labels"].get("reason", "core")] += entry["value"]
    return made


def _declared(service: Service, title: str, *, key: str | None = None, profile: str = "records",
              **more: Any) -> tuple[dict[str, Any], Counter[str]]:
    """The answer to a create, and who made it."""
    family, layer = {"records": ("records", "Records"), "planning": ("plans", "Planning")}[profile]
    fields, natural = (SCALARS, "[tool]") if profile == "records" else ("title: {type: string, required: true}", "[title]")
    arguments = {"operation": f"{family}.create", "arguments": {
        "manifest_path": f"{service.below}{layer}/{title}/_collection.md", "why": WHY,
        "manifest_text": manifest(title, fields, natural, profile=profile, **more)}}
    before = _made(service)
    return service.mcp("manage_memory", arguments, service.owner, key=key), _made(service) - before


def test_a_service_goes_on_from_a_declared_collection(service: Service) -> None:
    """Catches a create that no marker names, one that keeps its intent, and one whose request the core tells in another way
    than Python: the same call sent again would then be refused, or make a second collection."""
    for title, more in {"Later shelf": {}, "Named shelf": {"id": ident(0x31)},
                        "Shelf works": {"profile": "planning"}}.items():
        reply, made = _declared(service, title, key=f"key-{title}", **more)
        assert made == Counter(core=1), (reply, service.tail())
        again, made = _declared(service, title, key=f"key-{title}", **more)
        assert not made, again
        assert again.pop("replayed", None), again
        assert again == reply
        marker = json.loads(authority.marker_path(Path(service.environment["EVERMATTER_VAULT_PATH"])).read_text(encoding="utf-8"))
        assert [entry["manifest_path"] for entry in marker["collections"] if f"/{title}/" in entry["manifest_path"]]
    added = service.mcp("add_record", {"collection": "Later shelf", "item": {"tool": "maul"}, "why": WHY}, service.owner)
    assert "error" not in added, added
    assert [row["tool"] for row in service.mcp("query_records", {"collection": "Later shelf"}, service.owner)["rows"]] == ["maul"]


def test_a_policy_that_comes_in_a_create_gives_it_to_python(service: Service) -> None:
    """Catches a create that the core commits under the rights of a moment before."""
    (service.root / "fault").write_text("policy")
    _reply, made = _declared(service, "Odd rack")
    assert not (service.root / "fault").exists(), "no policy came in"
    assert made and not made["core"], made
    policy = Path(service.environment["EVERMATTER_VAULT_PATH"]) / "Knowledge Base/_Governance/scopes/boathouse.yaml"
    found = [policy] if policy.exists() else [*Path(service.environment["EVERMATTER_VAULT_PATH"]).rglob("scopes/boathouse.yaml")]
    assert found
    _reply, made = _declared(service, "Even rack")
    assert made and not made["core"], made
    found[0].unlink()  # this vault has no other rule
    service.until(lambda: _declared(service, f"Rack {time.monotonic_ns()}")[1] == Counter(core=1), 60)


def test_a_declared_create_that_waits_says_so_as_python_does(service: Service) -> None:
    """Catches an answer that says that the collection is served although no marker names it, or says it otherwise than
    Python, a second create that the core lays over the first, and a create that nothing finishes."""
    def waiting(title: str) -> tuple[dict[str, Any], Counter[str]]:
        (service.root / "unpublished").write_text("")
        told = _declared(service, title)
        assert not (service.root / "unpublished").exists(), "the publication of this create did not fail"
        return told

    def is_served(title: str) -> bool:
        return service.mcp("query_records", {"collection": title}, service.owner).get("rows") == []

    core, made = waiting("Slow shelf")
    assert made == Counter(core=1), core
    _reply, second = _declared(service, "Hasty shelf")
    assert second["core"] == 0 or is_served("Slow shelf")
    service.until(lambda: is_served("Slow shelf"), 60)
    subprocess.run([service.python, "-m", "evermatter", "save-core", "off"], env=service.environment, check=True)  # noqa: S603
    python, made = waiting("Lame shelf")
    assert not made

    def told(reply: dict[str, Any], title: str) -> str:
        return json.dumps(reply).replace(title, "T")

    assert set(core) == set(python), (core, python)
    assert core.get("warnings") and [told(each, "Slow shelf") for each in core["warnings"]] == [
        told(each, "Lame shelf") for each in python["warnings"]]
    service.until(lambda: is_served("Lame shelf"), 60)
