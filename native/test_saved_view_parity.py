"""Ask for the rows of a collection by a saved view, through Python and through the built read engine.

Python is the oracle: the engine gives the same JSON text, or it refuses by a named reason. Each test names what the
engine must serve and each refusal that it expects. Every vault is built in both layouts.

Run it as ``native/test_read_page_parity.py`` says.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import functools

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import (
    Asker,
    collection,
    engine_query,
    import_files,
    published,
    revise,
    walk,
    written,
)
from test_read_engine import PATIENT, built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import call, store_vault

from evermatter import init, kbdir, read_engine_client, records
from evermatter import server as server_module
from evermatter.collection_store import capability

pytestmark = pytest.mark.timeout(400)

CID = "00000000-0000-4000-8000-000000000031"

#: The clauses and the names are out of alphabetical order, as a reply keeps them.
VIEWS = """views:
  Tall Shelf: {query: {filters: [{value: 1.5, column: weight, op: gte}, {column: shelf, op: ne, value: C}], limit: 2}}
  sorted:
    sort: [weight, desc]
    query: {columns: [weight, title]}
  one: {query: {limit: 1}}
  empty: {query: {}}
  bare: {sort: [title, asc]}
  by map: {query: {filters: {shelf: B, lent: true}}}
  ascending: {query: {sort_by: weight, descending: false, columns: [title]}}
  dated: {query: {date_from: '1990-01-01', date_to: '2020-01-01', date_column: printed}}
  named date: {query: {date_from: '2025-01-01', columns: [title, date]}}
  members: {query: {filters: [{column: shelf, op: in, value: [B, A]}, {column: title, op: icontains, value: "Õ"}]}}
  missing: {query: {filters: [{column: weight, op: missing}]}}
  exists: {query: {filters: [{column: note, op: exists, value: null}, {column: weight, op: lt, value: 1000}]}}
  noted: {source_snapshot: SNAPSHOT, query: {expand_children: false, filters: [{column: note, op: nin, value: [x, "1"]}]}}
  \u00d5hus: {query: {filters: [{column: pages, op: gt, value: 10}], sort_by: pages}}
  counted: {query: {aggregate: count}}
  grouped: {query: {aggregate: 'group:shelf'}}
  today: {query: {date_from: today, date_column: printed}}
  week: {query: {date_from: -7d, date_column: printed}}
  by id: {query: {sort_by: record_id}}
""".replace("SNAPSHOT", "ab" * 32)

#: The views in two halves, for Python makes no collection with more views than its overview shows pages of.
HALVES = [VIEWS.splitlines(keepends=True)[1:][:11], VIEWS.splitlines(keepends=True)[1:][11:]]

SERVED = ["Tall Shelf", "sorted", "one", "empty", "bare", "by map", "ascending", "dated", "named date", "members", "missing",
          "exists", "noted", "\u00d5hus"]

BOOKS = f"""---
type: collection
exomem_id: {CID}
title: Books
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: sqlite
  source: Items
  format_version: 1
views:
{''.join(HALVES[0])}item_schema:
  natural_key: [title]
  fields:
    weight: {{type: number, unit: kg}}
    title: {{type: string, required: true}}
    shelf: {{type: enum, enum: [B, A, C]}}
    printed: {{type: date}}
    date: {{type: date}}
    pages: {{type: integer}}
    lent: {{type: boolean}}
    note: {{type: string}}
    plates: {{type: array, items: {{type: string}}}}
---
"""

#: The same books with a file for each, whose recipe leaves the note out of a browse.
FILED = BOOKS.replace("strategy: sqlite", "strategy: markdown-items").replace(
    "item_schema:\n", "item_presentation:\n  version: 1\n  title: title\n  summary: [shelf]\n  long_text:\n    - note\nitem_schema:\n")

ROWS = [
    {"title": "Tide tables", "weight": 2.5, "shelf": "B", "printed": "1998-05-04", "pages": 90, "lent": True, "note": "1"},
    {"title": "\u00d5unapuud", "weight": 1.5, "shelf": "A", "printed": "2019-12-31", "date": "2025-06-01", "plates": ["sour", "red"]},
    {"title": "Hand planes", "weight": 12, "shelf": "B", "pages": 9, "lent": False, "note": "worn \"spine\" \\"},
    {"title": "Moss atlas", "weight": 3, "shelf": "C", "printed": "2999-01-01", "note": "\u00f5"},
    {"title": "Ferns", "shelf": "A", "date": "2020-01-01"},
    {"title": "Knots", "weight": 2.5, "pages": 11},
]


@pytest.fixture(params=["nested", "root"])
def ask(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """Run ``scenario(client, asker, path)`` against a server on a vault of each layout and an engine beside it."""
    if request.param == "root":
        monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.ROOT)
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    served = []

    class Counted(Asker):
        async def compare(self, args: dict, shape: str) -> dict:
            oracle = await super().compare(args, shape)
            served.append(shape)
            return oracle

    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert kbdir.bound().layout.value == request.param
        base = "Knowledge Base/" if request.param == "nested" else ""

        async def run(scenario):
            async with Client(server_module.build_server(require_auth=False)) as client:
                asker = Counted(client, functools.partial(engine_query, engine_client, root))
                asker.root = root
                await scenario(client, asker, f"{base}Records/Books/_collection.md")

        yield lambda scenario: asyncio.run(run(scenario))
    assert served, "no case was compared"


def by_view(name: str, **more) -> dict:
    options = {"view": name, **more.pop("options", {})}
    return {"collection": CID, "options": options, **more}


async def every_view(client, asker, path: str, text: str) -> None:
    """Ask by each view, first by those that ``text`` holds, and then by the others in its place."""
    first, second = ("".join(half) for half in HALVES)
    for half in (first, second):
        if half == second:
            await revise(client, path, text.replace(first, second))
            await published(asker.root)
        for name in SERVED:
            if f"  {name}:" in half:
                reply = await asker.compare(by_view(name), name)
                assert reply["view"]["name"] == name and "projection" not in reply
        for name in LEFT:
            if f"  {name}:" in half:
                assert await asker.agree(by_view(name)) == "args_unported", name


#: Python answers these by a part that the engine has no port of: an aggregate needs its part of the frame.
LEFT = ["counted", "grouped", "by id"]


def test_a_view_gives_the_rows_that_python_gives(ask):
    async def scenario(client, asker, path):
        await collection(client, path, BOOKS, ROWS)
        await published(asker.root)
        sloped = await asker.compare(by_view("sorted"), "sorted")
        assert [row["title"] for row in sloped["rows"]][:2] == ["Ferns", "Hand planes"] and sloped["units"]
        # Every page of a view, by the token of the page before.
        await walk(asker, by_view("one"), len(ROWS))
        await walk(asker, by_view("Tall Shelf"), 4)
        # The collection by its path and by its title.
        for named in (path, "BOOKS", f"evermatter://memory/{CID}"):
            await asker.compare({**by_view("one"), "collection": named}, named)
        await every_view(client, asker, path, BOOKS)
        # A bound that is no date of its own is the day's of the call.
        for name in ("today", "week"):
            assert await asker.agree(by_view(name)) in (None, "args_unported"), name

    ask(scenario)


def test_the_name_of_a_view_is_read_letter_for_letter(ask):
    async def scenario(client, asker, path):
        await collection(client, path, BOOKS, ROWS[:2])
        await published(asker.root)
        await asker.compare(by_view("Tall Shelf"), "Tall Shelf")
        for name in ("tall shelf", "Tall Shelf ", "Tall  Shelf", "none", "x" * 200, "query"):
            assert (await asker.both(by_view(name)))[0].get("error"), name
            assert await asker.agree(by_view(name)) == "args_unported", name

    ask(scenario)


def test_an_argument_beside_a_view_is_pythons_to_judge(ask):
    async def scenario(client, asker, path):
        await collection(client, path, BOOKS, ROWS)
        await published(asker.root)
        first = await asker.compare(by_view("one"), "one")
        more = first["continuation"]
        await asker.compare(by_view("one", more=more), "the next page")
        beside = [{"limit": 2}, {"columns": ["title"]}, {"filters": [{"column": "shelf", "value": "A"}]}, {"sort_by": "title"},
                  {"options": {"detail": "full"}}, {"options": {"aggregate": "count"}}, {"date_from": "2000-01-01"},
                  {"more": more[:-1] + ("0" if more[-1] != "0" else "1")}]
        for args in beside:
            assert await asker.agree(by_view("one", **args)) == "args_unported", args
        # A token of another view, and one of the same query without the view.
        assert await asker.agree(by_view("empty", more=more)) == "args_unported"
        plain = await asker.compare({"collection": CID, "limit": 1}, "without a view")
        assert await asker.agree(by_view("one", more=plain["continuation"])) == "args_unported"
        assert await asker.agree({"collection": CID, "limit": 1, "more": more}) == "args_unported"

        # A row that is saved between two pages makes the token old.
        await collection_row(client, path, {"title": "Late moss"})
        assert await asker.agree(by_view("one", more=more)) == "args_unported"
        await walk(asker, by_view("one"), len(ROWS) + 1)

    ask(scenario)


async def collection_row(client, path: str, row: dict) -> None:
    await call(client, "record_memory", {"action": "append", "collection": path, "item": row, "why": "One more"})


def test_a_view_follows_its_manifest(ask):
    """The reply names the version of the manifest that the view stands in, and a view can lose its field."""
    async def scenario(client, asker, path):
        await collection(client, path, BOOKS, ROWS)
        await published(asker.root)
        before = await asker.compare(by_view("sorted"), "sorted")
        await revise(client, path, BOOKS.replace("sort: [weight, desc]", "sort: [weight, asc]"))
        after = await asker.compare(by_view("sorted"), "revised")
        assert before["view"]["identity"] != after["view"]["identity"] and before["rows"] != after["rows"]
        same = await asker.compare(by_view("empty"), "empty")
        assert same["view"]["definition"] == {"query": {"filters": []}}

    ask(scenario)


@pytest.mark.parametrize("definition", [
    "{query: {filters: [{column: gone, value: x}]}}", "{query: {columns: [title, gone]}}", "{query: {limit: 0}}",
    "{query: {filters: [{column: shelf, value: D}]}}", "{sort: [title, up]}", "{query: {sql: 'select title from rows'}}",
    "{query: {version: 1, where: {field: shelf, op: eq, value: B}}}"])
def test_a_view_that_python_reads_otherwise_is_left_to_it(ask, definition):
    async def scenario(client, asker, path):
        text = BOOKS.replace("views:\n", f"views:\n  odd: {definition}\n")
        try:
            await collection(client, path, text, ROWS[:2])
        except AssertionError as error:
            # The store takes no manifest with such a view, so there is none to ask for.
            assert "SAVED_VIEW" in str(error)
            await collection(client, path, BOOKS, ROWS[:2])
        await published(asker.root)
        await asker.compare(by_view("one"), "one")
        assert await asker.agree(by_view("odd")) == "args_unported"

    ask(scenario)


def test_rows_with_files_answer_a_view(ask, monkeypatch, engine):  # noqa: F811
    async def scenario(client, asker, path):
        with monkeypatch.context() as patch:
            # The store keeps the files of a collection that it took in, but it creates no such collection.
            patch.setattr(records, "require_store_storage", lambda _manifest: None)
            await collection(client, path, FILED, ROWS[:2] + ROWS[4:])
        await written(asker.root)
        await asyncio.to_thread(import_files, asker.root)
        await published(asker.root)
        reply = await asker.compare(by_view("empty"), "files")
        # A browse leaves the note out, and a view does not.
        assert any("note" in row for row in reply["rows"]) and len(reply["source_versions"]) == 5
        await walk(asker, by_view("one"), 4)

        looks = engine[1].with_name("looks")
        looks.write_text("3")
        assert await asker.agree(by_view("empty")) == "deadline"
        looks.unlink()
        await every_view(client, asker, path, FILED)

    ask(scenario)


def test_a_reply_near_the_cap_is_left_to_python(ask):
    async def scenario(client, asker, path):
        rows = [{"title": f"Volume {number}", "note": "\u00f5 leaf " * 200, "weight": number} for number in range(40)]
        await collection(client, path, BOOKS, rows)
        await published(asker.root)
        await asker.compare(by_view("one"), "one")
        assert await asker.agree(by_view("empty")) == "page_unported"
        await asker.compare(by_view("sorted"), "two columns")

    ask(scenario)


def test_the_day_of_a_view_is_the_day_of_the_call(ask):
    """What a date has passed since is told by the day in the frame, and not by the day that the view was saved."""
    async def scenario(client, asker, path):
        day = dt.date.today() + dt.timedelta(days=400)
        await collection(client, path, BOOKS, [{"title": "Almanac", "printed": day.isoformat()}])
        await published(asker.root)
        await asker.compare(by_view("empty"), "today")

        def later(state: dict) -> dict:
            return {**state, "day": {**state["day"], "today": (day + dt.timedelta(days=2)).isoformat()}}

        _oracle, served = await asker.both(by_view("empty"), change=later)
        assert "has passed" in str(served.reply["rows"])

    ask(scenario)
