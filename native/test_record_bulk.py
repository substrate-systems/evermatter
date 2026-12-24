"""The engine saves many rows in one call as Python does: the same rows in every table, and the same stored result.

Each call below goes to the public tool of a Python server, and the engine saves it again on a copy of the store as that
call found it (`test_record_saves.py`). A row that Python rejects is in the calls that go through too: the reply names it,
and no table has a trace of it. A call that the engine does not take must come back by the name below.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_bulk.py``. It takes the binary
that `test_record_saves.py` takes.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import test_record_saves as saves
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import call, collection
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_saves import (
    DRIVER,
    FAULTS,
    NEW,
    RECORDS,
    TODAY,
    WRONG,
    asked,
    captured,
    compared,
    pages,  # noqa: F401
    store,  # noqa: F401
    tables,
    wrong,
)
from test_save_protocol import client, grant  # noqa: F401

from evermatter import __version__, save_protocol, source_custody
from evermatter import server as server_module
from evermatter.collection_store import chain, connection, history, tokens

pytestmark = pytest.mark.timeout(900)

SOURCES, EVIDENCE = "Knowledge Base/Sources/Quay letters", "Knowledge Base/Evidence/Quay counts"
WHY = "An invented count."


def manifest(number: int, title: str, more: str, fields: str) -> tuple[str, str]:
    return f"{RECORDS}/{title}/_collection.md", f"""---
type: collection
exomem_id: 00000000-0000-4000-8000-0000000000{number:02x}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage: {{strategy: sqlite, source: Items, format_version: 1}}
{more}
{fields}---
"""


#: A collection with everything that a save of a row keeps beside it: links and what cites them, dates, totals, an index
#: over cells, and a time index. Its fields stand out of their alphabetical order.
SLIPS = manifest(0xE0, "Slip register", """dated: {starts: built, ends: moored, state: rig}
projects: [Piers]
indexes:
  by_when: {keys: [{field: moored}, {field: tons}]}
rollups:
  by_week: {bucket: week, timestamp: built, group_by: [rig], values: {tons: [sum, max], crew: [avg, latest]}}
item_schema:
  natural_key: [boat]""", """  fields:
    boat: {type: string, required: true}
    built: {type: date}
    moored: {type: datetime}
    tons: {type: number}
    crew: {type: integer}
    afloat: {type: boolean}
    rig: {type: enum, enum: [sloop, ketch]}
    berths: {type: array, items: {type: string}}
    home: {type: link}
    sources: {type: array, items: {type: link}}
    note: {type: string}
""")
#: Rows that may lack a part of their natural key, and that keep no link to what they cite.
BUOYS = manifest(0xE1, "Buoy watch", "item_schema:\n  natural_key: [buoy, seen]", """  fields:
    buoy: {type: string, required: true}
    seen: {type: date}
    lamp: {type: string}
    bearing: {type: integer}
""")
#: Rows that never fill their natural key, in a collection whose field `sources` is no list of links.
TOOLS = manifest(0xE2, "Tool shed", "item_schema:\n  natural_key: [tool, serial]", """  fields:
    tool: {type: string, required: true}
    sources: {type: string}
    count: {type: integer}
    serial: {type: string}
""")
SLIP, BUOY, TOOL = "Slip register", "Buoy watch", "Tool shed"


def letter(title: str, number: int | None, header: str = "", *, folder: str = SOURCES) -> tuple[str, str]:
    """A page that another writer left, so Python keeps no custody of it."""
    own = "" if number is None else f"exomem_id: 00000000-0000-4000-8000-{number:012x}\n"
    return f"{folder}/{title}.md", f"---\ntype: source\ntitle: {title}\n{own}{header}---\n# {title}\n\nTwo boats lay there.\n"


ICE, FOG, TIDE = (f"{SOURCES}/{title} letter.md" for title in ("Ice", "Fog", "Tide"))
COUNT, NAMELESS = f"{EVIDENCE}/Spring count.md", f"{SOURCES}/Nameless letter.md"
CUSTODY, TWICE, ALIAS = (f"{SOURCES}/{title} letter.md" for title in ("Kept", "Twice", "Alias"))
ACCENT = f"{SOURCES}/\u00c9tude letter.md"
PAGES = [
    letter("Ice letter", 0xF1), letter("Fog letter", 0xF2), letter("Tide letter", 0xF3),
    letter("Spring count", 0xF4, folder=EVIDENCE), letter("Nameless letter", None), letter("Kept letter", 0xF5),
    letter("Twice letter", 0xF6, f"exomem_id: 00000000-0000-4000-8000-{0xF6:012x}\n"),
    letter("Alias letter", 0xF7, "place: &quay North\nother: *quay\n"), letter("\u00c9tude letter", 0xF8),
    letter("Shared letter", 0xF9), letter("Linked letter", 0xFA, folder="Knowledge Base/Sources/Pier letters"),
    ("Knowledge Base/Notes/Quay.md", "---\ntype: note\nexomem_id: 00000000-0000-4000-8000-0000000000fb\ntitle: Quay\n---\n# Quay\n"),
]


class Bulk:
    """A call with many rows, as `test_record_saves.captured` asks it, and the reason why the engine gives it back."""

    tool, row, is_stale, corrects, held = "change_records", None, False, None, None
    #: The store whose container each call names as it stands.
    path: Path | None = None

    def __init__(self, name: str, title: str, rows: Any, reason: str | None = None, /, **more: Any) -> None:
        self.name, self.reason = name, reason
        self._call = {"collection": title, "rows": rows, "why": WHY, **more}
        self._args: dict[str, Any] | None = None

    @property
    def args(self) -> dict[str, Any]:
        if self._args is None:
            given = {"expected_container_hash": container(self.path, self._call["collection"]), **self._call}
            self._args = {"operation": "records.bulk_upsert", "arguments": given}
        return self._args


def container(path: Path, title: str) -> str:
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as conn:
        return tokens.container_hash(*conn.execute(
            "SELECT collection_id,generation,audit_head FROM collections WHERE manifest_path LIKE '%/'||?||'/%'", (title,)).fetchone())


def row(source: str | None = None, /, *, body: str | None = None, at: str | None = None, **item: Any) -> dict[str, Any]:
    said = {"source": source, "body": body, "effective_at": at}
    return {"item": item, **{name: value for name, value in said.items() if value is not None}}


FULL = {"boat": "\u00c9tude", "built": "1998-05-04", "moored": "2026-01-02T03:04:05Z", "tons": 12.5, "crew": 3, "afloat": True,
        "rig": "sloop", "berths": ["south", "north"], "home": "[[Quay]]", "note": "Two lines\nand a \"quote\""}
#: The longest reason that leaves no place for what is added to it for each row.
LONG = "An invented count of the boats " + "x" * 460

FIRST = [
    # New rows alone, all from one page.
    Bulk("one_row", BUOY, [row(buoy="North", seen="2026-01-02", bearing=10)], source=ICE),
    Bulk("two_rows", BUOY, [row(buoy="South", seen="2026-01-02"), row(buoy="Aft", seen="2026-01-03", lamp="red", body="Seen.\n")], source=ICE),
    Bulk("random_keys", BUOY, [row(buoy="West"), row(buoy="East", seen="2026-01-04"), row(buoy="West")], source=ICE),
    Bulk("no_natural_key", TOOL, [row(tool="saw", count=2), row(tool="adze"), row(tool="saw", sources="the shed")], source=COUNT),
    Bulk("a_page_without_an_id", TOOL, [row(tool="awl")], source=NAMELESS),
    Bulk("every_type", SLIP, [row(**FULL), row(boat="Brent", moored="2026-01-02T03:04:05.120+02:00", tons=7, crew=-1, rig="ketch", berths=[]),
                              row(boat="Avocet", moored="2026-01-02T03:04:06Z", built="1998-05-06", note="")], source=ICE),
    Bulk("as_many_as_a_call_holds", SLIP, [
        row(boat=f"Boat {number:03}", tons=number, rig=("sloop", "ketch")[number % 2], built=f"2026-01-{number % 28 + 1:02}")
        for number in range(500)], source=ICE),
    Bulk("more_than_a_call_holds", SLIP, [row(boat=f"Boat {number:03}") for number in range(501)], "args_unported", source=ICE),
    Bulk("more_keys_than_were_sent", TOOL, [row(tool=f"Nail {number}") for number in range(40)], "no_ids", source=ICE),
]
CITED = [
    Bulk("a_page_for_each", SLIP, [row(ICE, boat="Dunlin"), row(FOG, boat="Curlew", sources=["[[Quay]]"]), row(COUNT, boat="Eider"),
                                   row(boat="Gannet", sources=None), row(boat="Fulmar", sources=[f"[[{TIDE[:-3]}]]"])], source=TIDE),
    Bulk("pages_without_a_field", BUOY, [row(FOG, buoy="Mid", seen="2026-01-05"), row(ICE, buoy="Bow", seen="2026-01-05"),
                                         row(NAMELESS, buoy="Keel", seen="2026-01-05")]),
    Bulk("an_accent", BUOY, [row(ACCENT, buoy="Accent", seen="2026-01-05")]),
    Bulk("no_page_with_links", SLIP, [row(boat="Merlin")], "collection_shape", source=NAMELESS),
    Bulk("no_such_page", BUOY, [row(buoy="Lost")], "page_unported", source=f"{SOURCES}/Lost letter.md"),
    Bulk("one_row_has_no_such_page", BUOY, [row(buoy="Found", seen="2026-01-06"), row(f"{SOURCES}/Lost letter.md", buoy="Lost")],
         "page_unported", source=ICE, on_reject="skip"),
    Bulk("a_title", BUOY, [row(buoy="Title")], "page_unported", source="Ice letter"),
    Bulk("a_link", BUOY, [row(buoy="Link")], "page_unported", source="[[Ice letter]]"),
    Bulk("another_case", BUOY, [row(buoy="Case")], "page_unported", source=ICE.replace("Ice", "ice")),
    Bulk("another_ending", BUOY, [row(buoy="Ending")], "page_unported", source=ICE.replace(".md", ".MD")),
    Bulk("apart_letters", BUOY, [row(buoy="Letters")], "page_unported", source=ACCENT.replace("\u00c9", "E\u0301")),
    Bulk("another_spelling", BUOY, [row(buoy="Spelling")], "page_unported", source=ICE.replace("Sources/", "Sources//")),
    Bulk("a_note", BUOY, [row(buoy="Note")], "page_unported", source="Knowledge Base/Notes/Quay.md"),
    Bulk("a_page_in_custody", BUOY, [row(buoy="Custody")], "page_unported", source=CUSTODY),
    Bulk("a_key_twice_in_a_header", BUOY, [row(buoy="Twice")], "page_unported", source=TWICE),
    Bulk("an_alias_in_a_header", BUOY, [row(buoy="Alias")], "page_unported", source=ALIAS),
    Bulk("a_second_name_on_disk", BUOY, [row(buoy="Shared")], "page_unported", source=f"{SOURCES}/Shared letter.md"),
    Bulk("a_folder_that_is_a_link", BUOY, [row(buoy="Linked")], "page_unported",
         source="Knowledge Base/Sources/Pier letters/Linked letter.md"),
]
STORED = [
    Bulk("replaced", SLIP, [row(boat="Brent", crew=2, note="Seen.")], source=ICE),
    Bulk("unchanged_and_others", SLIP, [
        row(TIDE, boat="Fulmar", sources=[f"[[{TIDE[:-3]}]]"]), row(boat="Knot", tons=2.5), row(boat="Brent", crew=3, rig="sloop", built="2026-02-01")],
        source=FOG),
    Bulk("all_unchanged", SLIP, [row(TIDE, boat="Fulmar")], "args_unported"),
    Bulk("the_body_stays", BUOY, [row(buoy="Aft", seen="2026-01-03", lamp="green")], source=FOG),
    Bulk("another_body", BUOY, [row(buoy="Aft", seen="2026-01-03", lamp="green", body="Again.\n"), row(buoy="Aft", seen="2026-01-04")], source=FOG),
    Bulk("no_body_left", BUOY, [row(buoy="Aft", seen="2026-01-03", lamp="green", body="")], source=FOG, effective_at="2026-02-01"),
    Bulk("a_time_for_all", BUOY, [row(buoy="Dated", seen="2026-01-07", bearing=1), row(buoy="North", seen="2026-01-02", bearing=11)],
         source=ICE, effective_at=TODAY),
    Bulk("a_time_for_each", SLIP, [
        row(at="2026-01-05", boat="Teal", crew=1), row(at="2026-01-02T03:04:05.120+02:00", boat="Ruff", crew=1, tons=1),
        row(boat="Smew", crew=1)], source=ICE, effective_at="2026-01-03"),
    Bulk("a_later_time", SLIP, [row(at="2026-01-06", boat="Teal", crew=2, tons=3), row(at="2026-01-05", boat="Ruff", tons=2)], source=FOG),
    Bulk("a_malformed_time", SLIP, [row(at="2026-01-06", boat="Teal", crew=9)], "args_unported", source=FOG, effective_at="soon"),
    Bulk("a_malformed_time_of_a_row", SLIP, [row(at="soon", boat="Teal", crew=9), row(boat="Pipit")], "args_unported", source=FOG, on_reject="skip"),
    Bulk("a_time_to_come", SLIP, [row(boat="Pipit")], "args_unported", source=FOG, effective_at="2999-01-01"),
    *[saves.change(f"{name}_taken_back", "retract", row=name, collection=title)
      for title, name in ((SLIP, "Teal"), (SLIP, "Smew"), (BUOY, "Dated"))],
    Bulk("back_again", SLIP, [row(boat="Teal", crew=4), row(boat="Ibis"), row(boat="Smew", crew=2)], source=TIDE),
    Bulk("back_with_a_time", BUOY, [row(at=TODAY, buoy="Dated", seen="2026-01-07", lamp="white")], source=TIDE),
]
REJECTED = [
    Bulk("a_key_twice", SLIP, [
        row(boat="Snipe", crew=1), row(boat="Snipe", crew=2), row(boat="Knot", tons=2.5), row(boat="Stint")], source=FOG, on_reject="skip"),
    Bulk("twice_after_an_unchanged_one", SLIP, [row(FOG, boat="Snipe", crew=1), row(FOG, boat="Snipe", crew=5), row(ICE, boat="Whimbrel")],
         on_reject="skip"),
    Bulk("no_page_at_the_start", BUOY, [row(buoy="A", seen="2026-01-08"), row(ICE, buoy="B", seen="2026-01-08"), row(ICE, buoy="C")], on_reject="skip"),
    Bulk("no_page_in_the_middle", BUOY, [row(ICE, buoy="D"), row(buoy="E"), row(ICE, buoy="F", seen="2026-01-08")], on_reject="skip"),
    Bulk("no_page_at_the_end", BUOY, [row(ICE, buoy="G", seen="2026-01-08"), row(buoy="H")], on_reject="skip"),
    # The rejected row is before its field's last value. The one after it with its key is not, and has the key.
    Bulk("too_early", SLIP, [
        row(at="2026-01-02", boat="Ruff", crew=7, tons=9), row(boat="Ruff", crew=8), row(at="2026-01-01", boat="Teal", crew=4)],
        source=ICE, on_reject="skip"),
    # Python alone goes on from a row that cites a page. This one keeps the key of its first name.
    saves.edit("another_name", "Bow", "collection_shape", collection=BUOY, changes={"buoy": "Taken", "seen": "2026-01-09"}),
    Bulk("a_key_that_another_row_has", BUOY, [row(buoy="Taken", seen="2026-01-09"), row(buoy="Free", seen="2026-01-09")], source=ICE, on_reject="skip"),
    Bulk("too_long_a_reason", BUOY, [row(f"{SOURCES}/Tide letter.md", buoy="I"), row(buoy="J", seen="2026-01-08")],
         "args_unported", source=FOG, on_reject="skip", why=LONG),
    Bulk("too_long_a_reason_for_some", SLIP, [row(ICE, boat=f"Skiff {number}") for number in range(11)], on_reject="skip",
         why="x" * (512 - len(" | bulk 123456789012 9/11"))),
    *[Bulk(f"abort_with_a_bad_row_{at}", SLIP, rows, "args_unported", **more) for at, rows, more in (
        ("first", [row(boat="Loon"), row(ICE, boat="Grebe")], {}), ("last", [row(ICE, boat="Loon"), row(boat="Grebe")], {"on_reject": "abort"}))],
    Bulk("nothing_is_left", SLIP, [row(boat="Loon")], "args_unported", on_reject="skip"),
    Bulk("unknown_field", SLIP, [row(boat="Loon", sails=2), row(boat="Grebe")], "args_unported", source=ICE, on_reject="skip"),
    Bulk("wrong_type", SLIP, [row(boat="Loon", crew="many"), row(boat="Grebe")], "args_unported", source=ICE, on_reject="skip"),
    Bulk("wrong_shape", SLIP, [{"boat": "Loon"}, row(boat="Grebe")], "args_unported", source=ICE, on_reject="skip"),
    Bulk("an_origin", SLIP, [row(boat="Loon", body="<!-- exomem-origin: {} -->")], "args_unported", source=ICE),
    Bulk("a_stale_container", SLIP, [row(boat="Loon")], "args_unported", source=ICE, expected_container_hash="0" * 64),
    Bulk("no_rows", SLIP, [], "args_unported", source=ICE),
    saves.add("a_wrong_row", "args_unported", collection=SLIP, item={"boat": "Merganser", "crew": "many"}),
    Bulk("a_held_row", SLIP, [row(boat="Merganser")], "args_unported", source=ICE),
    Bulk("beside_a_held_row", SLIP, [row(boat="Scoter")], source=ICE),
]
CASES = [*FIRST, *CITED, *STORED, *REJECTED]


GIVEN = saves._given  # noqa: SLF001


def given(after: Path, terminal: dict[str, Any] | None, held: str | None) -> dict[str, Any]:
    """The clock and the ids of the save of many rows, in the order in which the engine draws them."""
    if terminal is not None and terminal["leaf_result"]["operation"] != "bulk_upsert":
        return GIVEN(after, terminal, held)
    said = GIVEN(after, None, held)
    if terminal is None or terminal["leaf_result"].get("committed") is not True or not after.exists():
        # As many as a worker sends.
        return {**said, "ids": [f"{number:032x}" for number in range(1, save_protocol.IDS + 1)]}
    leaf = terminal["leaf_result"]
    with closing(sqlite3.connect(after)) as conn:
        number, at = conn.execute("SELECT txn_id,committed_at FROM txns ORDER BY commit_seq DESC LIMIT 1").fetchone()
        operations = conn.execute("SELECT DISTINCT dep_operation FROM version_source_bindings WHERE auth_txn_id=?", (number,)).fetchall()
    keys = [entry["item_key"] for entry in leaf["rows"] if entry.get("identity") == "generated"]
    operation = operations[0][0] if operations else f"{1:032x}"
    drawn = [*keys, f"{leaf['batch_id']}{0:020x}", operation, f"{leaf['first_transition']}{0:08x}"]
    clock = dt.datetime.fromisoformat(at)
    return {**said, "release": __version__, "request_id": terminal["request_id"], "receipt_id": terminal["receipt_id"],
            "at_ns": int(clock.timestamp()) * 10**9, "day": clock.date().isoformat(), "ids": [each.replace("-", "") for each in drawn]}


async def prepare(vault: Path, server: Client, registers: Any = (SLIPS, BUOYS, TOOLS)) -> None:
    for page, text in PAGES:
        await asyncio.to_thread(save, vault, page, text)
    custody = source_custody.manifest_root(vault).relative_to(vault).as_posix()
    await asyncio.to_thread(save, vault, f"{custody}/00000000-0000-4000-8000-{0xF5:012x}.json", "{}\n")
    for path, text in registers:
        await collection(server, path, text, [])
    # The projector writes the files, and the engine takes no page whose file it cannot see.
    await asyncio.to_thread(saves.until, lambda: all((vault / page).is_file() for page, _ in PAGES), 60)


async def row_id(server: Client, title: str, named: str) -> str:
    """The id of the row that a case names by its first field."""
    field = {SLIP: "boat", BUOY: "buoy", TOOL: "tool"}[title]
    (found,) = (await call(server, "query_records", {
        "collection": title, "filters": [{"column": field, "op": "eq", "value": named}]}))["rows"]
    return found["id"]


@pytest.fixture
def served(vault_root, tmp_path, monkeypatch) -> Path:  # noqa: F811
    monkeypatch.setattr(Bulk, "path", connection.store_path(vault_root))
    monkeypatch.setattr(saves, "_given", given)
    monkeypatch.setattr(saves, "row_id", row_id)
    folder = tmp_path / "saves"
    # A second name and a link are on the disk alone, so the store and Python's reply are as without them.
    aliased = {"a_second_name_on_disk", "a_folder_that_is_a_link"}
    filed = shutil.copytree

    def copied(source: Any, to: Any, *args: Any, **named: Any) -> Any:
        made = filed(source, to, *args, **named)
        name = Path(to).name.removesuffix(".files")
        if name in aliased and Path(to).parent == folder:
            letters = Path(to) / "Knowledge Base/Sources"
            if name == "a_second_name_on_disk":
                os.link(letters / "Quay letters/Shared letter.md", letters / "Second name.md")
            else:
                (letters / "Pier letters").rename(letters / "Other letters")
                (letters / "Pier letters").symlink_to(letters / "Other letters", target_is_directory=True)
        return made

    monkeypatch.setattr(saves.shutil, "copytree", copied)

    async def begun(server: Client) -> None:
        await prepare(vault_root, server)
        await saves.plans(server)  # `captured` waits for the folder of the plans too

    return captured(vault_root, folder, monkeypatch, CASES, begun)


#: What another writer changes between the decision and the turn: a page that one row alone cites, by its text and by its
#: place, a page that the rows link to, Python's custody of a cited page, a refused row and the row under one of the keys.
OVERTAKEN = {
    **{name: saves.OVERTAKEN[name] for name in ("generation", "manifest", "history", "totals", "times", "next_encoding", "other_table")},
    "page": f"UPDATE store_pages SET sha256={WRONG},revision=revision+1 WHERE path='{FOG}'",
    "page_gone": f"DELETE FROM store_pages WHERE path='{COUNT}'",
    "page_without_its_id": f"UPDATE store_pages SET body=CAST(replace(CAST(body AS TEXT),'exomem_id','another_id') AS BLOB) WHERE path='{TIDE}'",
    "custody": "UPDATE store_pages SET "
               "path=replace(path,'0000000000f5','0000000000f2') WHERE path LIKE '%0000000000f5.json'",
    "link": "UPDATE identities SET exomem_id='00000000-0000-4000-8000-0000000000aa' WHERE path='Knowledge Base/Notes/Quay.md'",
    "refused_row": "INSERT INTO held_candidates(held_id,collection_id,kind) SELECT 'another',collection_id,'write-refusal' "
                   "FROM collections WHERE manifest_path LIKE '%Slip register%'",
}
#: Every way in which a row is left out, and every outcome, as the replies of the cases have them.
CODES = {"SOURCE_REQUIRED", "DUPLICATE_ROW_KEY", "RECORD_NATURAL_KEY_CONFLICT", "AUDIT_RATIONALE_TOO_LONG", "EFFECTIVE_BEFORE_CURRENT"}


def driven(binary: str, served: Path) -> None:  # noqa: F811
    asked = [binary, "--exact", DRIVER, "--ignored", "--nocapture"]
    subprocess.run(asked, check=True, env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(served)})  # noqa: S603


def test_a_save_of_many_rows_stores_what_python_stores(served, binary):  # noqa: F811
    """Catches a wrong byte in any row that a save writes, a row that it leaves out or that a rejected one left, and a call
    that the engine would commit although Python refuses it or stores something else for it."""
    for name, change in OVERTAKEN.items():
        saves._again(served, f"overtaken_{name}", "a_page_for_each", between=change)  # noqa: SLF001
    driven(binary, served)
    calls = {case.name: json.loads((served / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    made = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in served.glob("*.made")}
    found = {case.name: compared(calls[case.name], case, served) for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text[:3000]}" for name, text in found.items() if text)
    assert {name: made[f"overtaken_{name}"] for name in OVERTAKEN} == dict.fromkeys(OVERTAKEN, {"refused": "conflict"})
    # A case that compares no row of its kind would prove nothing of it.
    leaves = [made[case.name]["terminal"]["leaf_result"] for case in CASES if case.reason is None and isinstance(case, Bulk)]
    rows = [entry for leaf in leaves for entry in leaf["rows"]]
    assert {entry["outcome"] for entry in rows} == {"inserted", "updated", "unchanged", "rejected"}
    assert {entry["code"] for entry in rows if entry["outcome"] == "rejected"} == CODES
    assert {entry.get("effective_basis") for entry in rows} == {None, "stated", "written"}
    assert max(leaf["counts"]["inserted"] for leaf in leaves) == 500
    assert any("canonical_links" in leaf for leaf in leaves)


def bulk(vault: Path, client: Any, store: Any, title: str, rows: list[dict[str, Any]], *, given: Any = None,  # noqa: F811
         confirm: Any = lambda _token: "g", **more: Any) -> save_protocol.SaveReply:
    """Ask the engine for a save of many rows, under the container as it stands unless the call names one."""
    call = {"collection": title, "why": WHY, "rows": rows, "expected_container_hash": container(store[0], title), **more}
    return asked(vault, client, store, "change_records", {"operation": "records.bulk_upsert", "arguments": call},
                 given=given, confirm=confirm)


#: One wrong row for each thing that the engine rebuilds from the store before it commits. Two are of the last row alone.
LAST = f"(SELECT row_id FROM audit_effects WHERE txn_id={NEW} ORDER BY ordinal DESC LIMIT 1)"
WRONG_ROWS = {
    **{name: FAULTS[name] for name in ("event", "link", "version", "head", "collection", "effect", "stated_time", "no_mark_of_a_time")},
    "last_row": ("item_rows", f"payload_hash={WRONG}", f"row_id={LAST}"),
    "last_version": ("versions", "body='Another text.'", f"row_id={LAST}"),
    "last_page": ("item_sources", "source_ref='Another page.md'", f"row_id={LAST}"),
    "reference": ("version_source_bindings", "canonical_ref='exomem://memory/00000000-0000-4000-8000-0000000000aa'", f"row_id={LAST}"),
    "cause": ("version_source_bindings", "dep_operation='another'", f"auth_txn_id={NEW}"),
    "no_whole_source": ("audit_effects", "dependency_current_complete=0", f"txn_id={NEW} AND ordinal=1"),
}


def test_a_save_of_many_rows_that_went_wrong_leaves_nothing(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a check that passes a row which Python's verifier refuses for ever, a save under a policy that came between
    its plan and its commit, a save that ran out of time half way, and one beside a machine that took the lease over."""
    (tmp_path / "journal").mkdir()
    rows = [row(boat="Brent", crew=2), row(FOG, boat="Knot", tons=2), row(boat="Avocet")]

    async def made() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server, [SLIPS])
            await call(server, "manage_memory", {"operation": "records.bulk_upsert", "arguments": {
                "collection": SLIP, "why": WHY, "source": ICE, "rows": [row(boat="Brent", crew=1)], "effective_at": "2026-01-02",
                "expected_container_hash": container(store[0], SLIP)}})

    def refused(**more: Any) -> str | None:
        assert grant() is None
        before = tables(store[0])
        reply = bulk(vault_root, client, store, SLIP, rows, source=ICE, effective_at="2026-02-01", **more)
        assert (reply.status, tables(store[0])) == (save_protocol.REFUSED, before), more
        return reply.reason

    asyncio.run(made())
    for what, fault in WRONG_ROWS.items():
        with wrong(store[0], fault):
            assert refused() == "store_error", what
    assert refused(confirm=lambda _token: "another policy") == "conflict"

    def taken(_token: int) -> str:
        raise RuntimeError("another machine has the lease")

    assert refused(confirm=taken) == "no_lease"
    assert refused(expected_container_hash="0" * 64) == "args_unported"
    assert grant() is None
    assert bulk(vault_root, client, store, SLIP, rows, source=ICE, effective_at="2026-02-01").status == save_protocol.SAVED


def test_python_goes_on_from_the_rows_of_one_save(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a save that Python cannot add a row to, read or prove, a second save for one request, and two saves that
    both started from one state of the collection."""
    (tmp_path / "journal").mkdir()

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server)
            ask = partial(asyncio.to_thread, bulk, vault_root, client, store)
            assert await asyncio.to_thread(grant) is None
            begun = container(store[0], SLIP)
            identity = "00000000-0000-4000-8000-0000000000bb"
            given_id = save_protocol.Given.here(request_id=identity, receipt_id=None)
            reply = await ask(SLIP, [row(boat="Brent", crew=1), row(FOG, boat="Knot", rig="sloop")], source=ICE, given=given_id)
            assert reply.status == save_protocol.SAVED, reply
            assert reply.terminal["leaf_result"]["counts"] == {"inserted": 2, "updated": 0, "unchanged": 0, "rejected": 0}
            # The same request once more, and another one that saw the same state.
            assert (await ask(SLIP, [row(boat="Brent", crew=1)], source=ICE, given=given_id)).status == save_protocol.REFUSED
            late = await ask(SLIP, [row(boat="Brent", crew=9)], source=ICE, expected_container_hash=begun)
            assert (late.status, late.reason) == (save_protocol.REFUSED, "args_unported")

            await call(server, "add_record", {"collection": SLIP, "why": WHY, "item": {"boat": "Heron", "crew": 4}})
            assert await asyncio.to_thread(grant) is None
            reply = await ask(SLIP, [row(boat="Brent", crew=2), row(boat="Heron", crew=4), row(boat="Knot", rig="ketch")], source=TIDE)
            assert (reply.status, reply.terminal["leaf_result"]["counts"]["updated"]) == (save_protocol.SAVED, 3)
            # Python takes the next batch from the container that the engine named.
            state = reply.terminal["leaf_result"]["after_container_hash"]
            more = await call(server, "manage_memory", {"operation": "records.bulk_upsert", "arguments": {
                "collection": SLIP, "why": WHY, "source": ICE, "rows": [row(boat="Knot", crew=5), row(boat="Merlin")],
                "expected_container_hash": state}})
            assert more["user_summary"].startswith("Saved"), more
            await call(server, "add_record", {"collection": SLIP, "why": WHY, "item": {"boat": "Curlew", "crew": 7}})
            rows = (await call(server, "query_records", {"collection": SLIP}))["rows"]
            assert {each["boat"]: each.get("crew") for each in rows} == {"Brent": 2, "Heron": 4, "Knot": 5, "Merlin": None, "Curlew": 7}
            seen = await call(server, "record_memory", {"action": "inspect", "collection": SLIP})
            assert seen["lifecycle_guards"]["expected_container_hash"] == container(store[0], SLIP)

    asyncio.run(run())
    with closing(sqlite3.connect(store[0])) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, "00000000-0000-4000-8000-0000000000e0")


def test_the_service_saves_as_many_rows_as_a_call_may_hold(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a save of the largest call that stops half way, or that leaves a part of its rows when its time is over."""
    (tmp_path / "journal").mkdir()

    async def made() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server)

    asyncio.run(made())
    rows = [row(boat=f"Boat {number:03}", tons=number) for number in range(500)]
    assert grant() is None
    before = tables(store[0])
    reply = bulk(vault_root, client, store, SLIP, rows, source=ICE)
    if reply.status == save_protocol.SAVED:
        assert reply.terminal["leaf_result"]["counts"]["inserted"] == 500
    else:  # An engine without optimizations may take longer than the turn may last.
        assert (reply.reason, tables(store[0])) == ("deadline", before)
