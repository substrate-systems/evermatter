"""Compare the engine's audit of outcomes and observations that no record reflects with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import json
import random
import sqlite3
import sys
import unicodedata
from contextlib import closing, contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from read_conformance.drawn_reviews import KINDS  # noqa: E402
from test_audit_dates_parity import EXPERIMENTS, Audit, ago, trial  # noqa: E402
from test_audit_indexes_parity import settled  # noqa: E402
from test_query_records_parity import import_files, written  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_day_parity import _call  # noqa: E402
from test_review_parity import LAYOUTS, held_at  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    audit,
    context_refs,
    due_state,
    due_state_queue,
    init,
    planning,
    read_door,
    read_engine_audit_outcomes_state,
    read_engine_client,
    records,
    source_corrections,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance import policy  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: held by the module, the shared fixtures isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

OUTCOMES = "unreflected_outcomes"
RECURRING = "recurring_outcomes"
OBSERVATIONS = "unreflected_observations"


def key(number: int) -> str:
    return f"00000000-0000-4000-8000-{number:012x}"


#: The ids do not sort as the titles and the paths do.
PLAN, SECOND, EVENTS, TWIN = key(0xA2), key(0xA1), key(0xB1), key(0xB2)
UNKNOWN = key(0xFF)


class Outcomes(Audit):
    """One vault with collections, and the two answers to an audit of them."""

    #: The due state that both answers read, as a door reads it. None leaves the service's own to them.
    due: Path | None = None
    #: The clock of both answers, or None for the machine's.
    now: dt.datetime | None = None

    @contextmanager
    def reading(self):
        """Python and the frame read the clock and the due state of this test."""
        with pytest.MonkeyPatch.context() as patch:
            if self.due is not None:
                patch.setattr(due_state, "state_path", lambda _root: self.due)
                patch.setattr(due_state_queue, "payload", lambda _root: due_state_queue.NOT_HELD)
            if (now := self.now) is not None:
                check = audit._check_unreflected_observations
                patch.setattr(audit, "_check_unreflected_observations", lambda *args, **more: check(*args, **{**more, "now": now}))
                clock = SimpleNamespace(date=dt.date, UTC=dt.UTC, datetime=SimpleNamespace(now=lambda _zone: now))
                patch.setattr(read_engine_audit_outcomes_state, "dt", clock)
            yield

    def python(self, args: dict) -> str:
        with self.reading():
            return super().python(args)

    def frame(self, categories: object = None) -> dict:
        with self.reading():
            frame = super().frame(categories)
        frame["digests"]["governance"] = read_engine_client.governance_digest(self.root)
        return frame

    def path(self, relative: str) -> str:
        """The compiled folders of a vault without the layer above them stand at its root."""
        if self.managed == LAYOUTS["root"] and relative.startswith("Notes/Failures/"):
            relative = relative.removeprefix("Notes/")
        return super().path(relative)

    def sql(self, statement: str, *values) -> list:
        with closing(sqlite3.connect(connection.store_path(self.root), timeout=30)) as store:
            rows = store.execute(statement, values).fetchall()
            store.commit()
            return rows

    def place(self, text: str) -> str:
        layer = "Planning" if "semantic_profile: planning" in text else "Records"
        title = next(line for line in text.splitlines() if line.startswith("title: ")).removeprefix("title: ").strip("\"'")
        return self.path(f"{layer}/{title}/_collection.md")

    async def call(self, command: str, **args) -> dict:
        return await asyncio.to_thread(_call, self.root, command, **args)

    async def create(self, text: str, *rows: dict, place: str | None = None) -> str:
        """Make the collection with these rows, and give the path of its manifest."""
        path = place or self.place(text)
        command = "plan_memory" if "semantic_profile: planning" in text else "record_memory"
        await self.call(command, action="create", manifest_path=path, manifest_text=text, why="Start a list")
        if "strategy: sqlite" not in text:
            # A register with files comes into the store by the owner's import job alone.
            await written(self.root)
            await asyncio.to_thread(import_files, self.root)
        for row in rows:
            await self.add(path, row)
        return path

    async def add(self, path: str, row: dict) -> dict:
        command, verb = ("plan_memory", "add") if "/Planning/" in f"/{path}" else ("record_memory", "append")
        return await self.call(command, action=verb, collection=path, item=row, why="Note one more")

    async def revise(self, path: str, text: str) -> str:
        state = await self.call("record_memory", action="inspect", collection=path)
        await self.call("record_memory", action="revise", collection=path, manifest_text=text, why="Say it another way",
                        **state["lifecycle_guards"])
        return path

    async def asked(self, *categories: str) -> dict:
        """The reply in full, after both details gave Python's text and every page of a finding has a record."""
        await self.found(*categories)
        self.told["served"] -= 2
        return await self.same({"categories": list(categories), "detail": "full"})


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    # The store keeps the files of a register that it took in, but it creates no such register.
    for module in (records, planning):
        monkeypatch.setattr(module, "require_store_storage", lambda _manifest: None, raising=False)
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Outcomes(root, engine_client, LAYOUTS[request.param])


# --- Plan items that recorded events joined ---------------------------------------------------

SUMMARY = "storage: {strategy: sqlite, source: Items, format_version: 1}\n"
#: Each row has its own file.
FILES = "storage: {strategy: markdown-items, source: Items, format_version: 1}\n"
LOG = """storage:
  strategy: markdown-log
  source: Log.md
  format_version: 1
  section: {level: 2, title: Entries}
  item_heading:
    level: 3
    fields: [{name: day, type: date, format: '%Y-%m-%d'}, {name: tool, type: string}]
    separator: ' - '
  child_rows: {prefix: '- ', delimiter: '|', fields: [field, value], container_field: details}
  insertion: newest-first
"""


def manifest(ident: str, title: str, profile: str, natural: str, fields: str, more: str = "", storage: str = SUMMARY) -> str:
    return (f"---\ntype: collection\nexomem_id: {ident}\ntitle: {title}\nsemantic_profile: {profile}\ncollection_version: 1\n"
            f"schema_version: 1\nlifecycle: active\n{storage}item_schema:\n  natural_key: [{natural}]\n  fields:\n{fields}{more}---\n")


PLAN_FIELDS = "".join(
    f"    {name}: {{type: string{', required: true' if name == 'title' else ''}}}\n"
    for name in ("title", "kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "area", "parent", "tool"))
EVENT_FIELDS = """    tool: {type: string, required: true}
    day: {type: date, required: true}
    grade: {type: number}
    count: {type: integer}
    kept: {type: boolean}
"""
EVENT_ROWS = """    tool: {type: string, required: true}
    day: {type: date, required: true}
    details: {type: array, items: {type: object}}
"""
OPEN = {"kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "week"}


def plan(ident: str = PLAN, title: str = "Workshop", more: str = "", storage: str = SUMMARY) -> str:
    return manifest(ident, title, "planning", "title", PLAN_FIELDS + more, storage=storage)


def events(ident: str = EVENTS, title: str = "Bench log", *, to: str | None = f"exomem://memory/{PLAN}", join: str = "{tool: title}",
           storage: str = FILES) -> str:
    """A register that names a plan. A collection whose rows have no files can carry no such binding."""
    links = "" if to is None else f"links:\n  plans:\n    - reference: {to}\n      query: {{limit: 50}}\n      join: {join}\n"
    return manifest(ident, title, "records", "day, tool", EVENT_ROWS if storage == LOG else EVENT_FIELDS, links, storage)


def event(tool: str, day: int = 1, **more) -> dict:
    return {"tool": tool, "day": f"2026-08-{day:02d}", **more}


def titles(reply: dict) -> list[str]:
    return [finding["meta"]["plan_title"] for finding in reply["findings"]]


@pytest.mark.parametrize(("planned", "storage"), [(SUMMARY, FILES), (FILES, FILES), (SUMMARY, LOG)],
                         ids=["summary-files", "files-files", "summary-log"])
def test_an_open_item_that_events_joined_is_found_exactly_as_python_finds_it(side, planned, storage):
    async def scenario():
        async with serving():
            reply = await side.asked(OUTCOMES)
            assert reply["findings"] == [] and "metadata" not in reply
            plans = await side.create(plan(storage=planned), {**OPEN, "title": "Zinc bucket"},
                                      {**OPEN, "title": "Awl"})
            assert titles(await side.asked(OUTCOMES)) == []
            log = await side.create(events(storage=storage), event("Oak"))
            # An event of another name, in another letter case or in the other Unicode form joins nothing.
            assert titles(await side.asked(OUTCOMES)) == []
            await side.add(log, event("awl"))
            assert titles(await side.asked(OUTCOMES)) == []
            await side.add(log, event("Zinc bucket", 2))
            reply = await side.asked(OUTCOMES)
            assert titles(reply) == ["Zinc bucket"]
            [finding] = reply["findings"]
            assert finding["meta"]["joined_total"] == 1 and finding["meta"]["binding"] == {"tool": "title"}
            assert finding["meta"]["records_collection"] == log and finding["meta"]["plan_collection"] == plans
            before = finding["meta"]["signal_version"]
            for day in range(3, 14):
                await side.add(log, event("Zinc bucket", day))
            [finding] = (await side.asked(OUTCOMES))["findings"]
            assert finding["meta"]["joined_total"] == 12 and len(finding["meta"]["joined_records"]) == 8
            assert finding["meta"]["signal_version"] != before
            await side.add(log, event("Awl", 20))
            assert sorted(titles(await side.asked(OUTCOMES))) == ["Awl", "Zinc bucket"]
            # Each page that decided the reply has a record, also those that a finding does not list.
            served = await asyncio.to_thread(side.ask, {"categories": [OUTCOMES]})
            named = {record["path"] for record in served.records}
            assert {log, plans} <= named
            assert len(named) >= (14 if storage == FILES else 3)

    asyncio.run(scenario())
    assert set(side.told) == {"served"} and side.told["served"] == 7


def test_an_item_that_is_settled_or_shelved_is_not_found(side):
    """Each status of the registry, the vault's own too, and each lifecycle."""
    standing = (
        ("Planned", {}), ("Active", {"status": "active"}), ("Done", {"status": "completed"}),
        ("Dropped", {"status": "cancelled"}), ("Archived", {"status": "completed", "lifecycle": "archived"}),
        ("Blocked", {"status": "blocked"}), ("Candidate", {"status": "candidate", "commitment": "uncommitted", "horizon": "inbox"}),
        ("Cured", {"status": "cured"}), ("Drying", {"status": "drying"}),
    )

    async def scenario():
        async with serving():
            values = await side.call("schema_memory", subject="planning-values", operation="inspect")
            await side.call("schema_memory", subject="planning-values", operation="save", expected_hash=values["content_hash"],
                            proposal={"upsert": OWN_STATUSES}, why="Glue dries")
            made = await side.create(plan())
            log = await side.create(events())
            for day, (title, change) in enumerate(standing, 1):
                await side.add(made, {**OPEN, "title": title, **change})
                await side.add(log, event(title, day))
            found = titles(await side.asked(OUTCOMES))
            assert sorted(found) == ["Active", "Blocked", "Candidate", "Drying", "Planned"]

    asyncio.run(scenario())
    assert side.told == {"served": 1}


OWN_STATUSES = {"status.cured": {"attributes": {"class": "done"}}, "status.drying": {"attributes": {"class": "open"}}}


def test_a_binding_that_names_no_plan_or_no_field_is_told_and_the_coverage_is_unknown(side):
    async def scenario():
        async with serving():
            await side.create(plan(), {**OPEN, "title": "Awl"})
            await side.create(events(TWIN, "A stray log", to=f"exomem://memory/{UNKNOWN}"), event("Awl"))
            reply = await side.asked(OUTCOMES)
            assert reply["findings"] == [] and reply["metadata"]["coverage"][OUTCOMES] == "unknown"
            [row] = reply["metadata"][OUTCOMES]["unevaluated"]
            assert row["reason"] == "unresolved_planning_reference"
            await side.create(events(join="{tool: title, day: zeal, grade: codename}"), event("Awl"))
            # A reference that is none, one to a records collection, and a path that names nothing.
            await side.create(events(key(0xB3), "Bad id", to="evermatter://memory/none"), event("Awl"))
            await side.create(events(key(0xB4), "Records too", to=f"exomem://memory/{TWIN}"), event("Awl"))
            await side.create(events(key(0xB5), "No path", to="Planning/None/_collection.md"), event("Awl"))
            reply = await side.asked(OUTCOMES)
            told = {row["collection"].split("/")[-2]: row for row in reply["metadata"][OUTCOMES]["unevaluated"]}
            assert told["Bench log"]["fields"] == ["codename", "zeal"] and len(told) == 5
            # One binding that holds beside those that do not.
            await side.create(events(key(0xB6), "Good log"), event("Awl"))
            reply = await side.asked(OUTCOMES)
            assert titles(reply) == ["Awl"] and reply["metadata"]["coverage"][OUTCOMES] == "unknown"
            assert reply["meta"]["coverage"] == reply["metadata"]["coverage"]

    asyncio.run(scenario())
    assert side.told == {"served": 3}


def test_a_plan_is_named_by_either_scheme_or_by_its_path(side):
    async def scenario():
        async with serving():
            made = await side.create(plan(title="Caf\u00e9 plan"), {**OPEN, "title": "Awl"})
            assert "Caf\u00e9 plan" in made
            for at, to in enumerate((f"evermatter://memory/{PLAN}", f"EXOMEM://Memory/{PLAN}", made, f"/{made}", f'" {made} "',
                                     made.replace("/", "\\"))):
                await side.create(events(key(0xB0 + at), f"Log {at}", to=to), event("Awl"))
            reply = await side.asked(OUTCOMES)
            # Six findings of one item: they keep the order of the collections.
            assert [finding["meta"]["records_collection"].split("/")[-2] for finding in reply["findings"]] == [
                f"Log {at}" for at in range(6)]
            # What only Python reads.
            await side.create(events(key(0xC0), "Other id", to=f"exomem://memory/{PLAN.upper()}"), event("Awl"))
            await side.refused({"categories": [OUTCOMES]}, "name_unresolved")

    asyncio.run(scenario())
    assert side.told == {"served": 1, "name_unresolved": 1}


def test_a_join_over_several_fields_compares_the_texts_of_the_values(side):
    more = "    grade: {type: number}\n    count: {type: integer}\n    kept: {type: boolean}\n    day: {type: date}\n"
    rows = (
        ("Whole", {"grade": 2, "count": 7}, {"grade": 2, "count": 7}),
        ("Fraction", {"grade": 2.5, "count": 7}, {"grade": 2.5, "count": 7}),
        # 2 and 2.0 are two texts.
        ("Point", {"grade": 2.0, "count": 1}, {"grade": 2, "count": 1}),
        ("Small", {"grade": 0.0625, "count": 1}, {"grade": 0.0625, "count": 1}),
        ("Great", {"grade": 1234567.0, "count": 1}, {"grade": 1234567.0, "count": 1}),
        ("Nought", {"grade": 0, "count": 0}, {"grade": 0, "count": 0}),
        ("Missing", {"grade": 2}, {"grade": 2}),
        ("Half", {"grade": 2, "count": 3}, {"grade": 2, "count": 4}),
    )

    async def scenario():
        async with serving():
            made = await side.create(plan(more=more))
            # The pairs stand out of the order of the alphabet, which the finding keeps and its words do not.
            log = await side.create(events(join="{tool: title, grade: grade, count: count}"))
            truth = await side.create(events(TWIN, "Truth", join="{kept: kept, tool: title}"))
            for day, (title, item, said) in enumerate(rows, 1):
                await side.add(made, {**OPEN, "title": title, "kept": True, **item})
                await side.add(log, event(title, day, **said))
                await side.add(truth, event(title, day, kept=True))
            reply = await side.asked(OUTCOMES)
            found = titles(reply)
            assert {"Whole", "Fraction", "Small", "Great", "Nought"} <= set(found) and not {"Missing", "Half"} & set(found)
            assert list(reply["findings"][0]["meta"]["binding"]) == ["tool", "grade", "count"]
            assert " on count=count, grade=grade, tool=title, " in reply["findings"][0]["detail"]

    asyncio.run(scenario())
    assert side.told == {"served": 1}


def test_the_words_of_a_title_are_shown_as_python_shows_them(side):
    names = ("Cobbler's awl", 'Say "so"', "Both ' and \"", "Caf\u00e9 plane", "Cafe\u0301 plane", "\u6728\u306e\u9280\u884c", "tab\there",
             "back\\slash", "nbsp\u00a0saw", "\U0001fab5 log", "  Lead and trail  ", "stra\u00dfe", "\uff21\uff37\uff2c")

    async def scenario():
        async with serving():
            made = await side.create(plan(title='"Baker\'s caf\u00e9"'))
            log = await side.create(events(title="\"Cobbler's \u6728 log\""))
            for day, name in enumerate(names, 1):
                await side.add(made, {**OPEN, "title": name})
                await side.add(log, event(name, day))
            found = titles(await side.asked(OUTCOMES))
            # The two forms of one accent are two texts, and the register holds the first row of the two alone.
            [lost] = set(names) - set(found)
            assert unicodedata.normalize("NFC", lost) == names[3] and len(found) == len(names) - 1

    asyncio.run(scenario())
    assert side.told == {"served": 1}


# --- Rows that tell of one failure again --------------------------------------------------------

BINDING = """recurrence:
  group:
    field: notes
    target: {type: [failure]}
  occurred: seen
  outcome: state
  settled: [mended]
  settle: row
  threshold: 3
"""
FAULT_FIELDS = """    seen: {type: date}
    summary: {type: string, required: true}
    state: {type: enum, enum: [open, failed, mended, "yes"]}
    at: {type: datetime}
    notes: {type: array, items: {type: link}}
    near: {type: link}
"""
FAULTS = key(0xD1)


def faults(ident: str = FAULTS, title: str = "Faults", binding: str = BINDING, storage: str = SUMMARY) -> str:
    return manifest(ident, title, "records", "summary", FAULT_FIELDS, binding, storage)


def fault(summary: str, day: int | None, *notes: str, state: str | None = "open", **more) -> dict:
    row = {"summary": summary, "notes": list(notes), **more}
    if day is not None:
        row["seen"] = f"2026-0{1 + day // 100}-{day % 100:02d}"
    return row if state is None else {**row, "state": state}


def diagnosis(title: str | None, kind: str = "failure", number: int | None = None, more: str = "") -> str:
    named = "" if title is None else f"title: {title}\n"
    held = "" if number is None else f"exomem_id: {key(number)}\n"
    return f"---\ntype: {kind}\n{named}{held}{more}---\n\n# Why the glue fails\n"


def groups(reply: dict) -> dict[str, dict]:
    return {finding["path"]: finding["meta"] for finding in reply["findings"] if finding["category"] == RECURRING}


def test_rows_that_link_one_page_again_are_found_exactly_as_python_finds_them(side):
    async def scenario():
        async with serving():
            reply = await side.asked(RECURRING)
            assert reply["findings"] == [] and "metadata" not in reply
            # The names stand out of the order of the alphabet, and the paths too.
            await side.write({"Notes/Zinc rust.md": diagnosis("Zinc rust", number=0xE1), "Notes/Awl slips.md": diagnosis("Cobbler's awl"),
                              "Notes/Fine.md": diagnosis("Fine", "insight")})
            zinc, awl, fine = (side.path(f"Notes/{name}.md") for name in ("Zinc rust", "Awl slips", "Fine"))
            made = await side.create(faults(), fault("one", 9, zinc), fault("two", 2, zinc, awl))
            assert groups(await side.asked(RECURRING)) == {}
            # Without a date a row comes first. A link that is written twice counts once.
            await side.add(made, fault("three", None, zinc, f"[[{zinc}]]", zinc, state=None))
            [(path, meta)] = groups(await side.asked(RECURRING)).items()
            assert path == zinc and (meta["first_open"], meta["last_open"], meta["group_title"]) == (None, "2026-01-09", "Zinc rust")
            assert meta["group"] == f"evermatter://memory/{key(0xE1)}"
            await side.add(made, fault("four", 3, awl, state="failed"))
            await side.add(made, fault("five", 103, awl, state="yes"))
            await side.add(made, fault("six", 4, zinc, awl, state="mended"))
            await side.add(made, fault("loose", 5, fine))
            await side.add(made, fault("alone", 5))
            await side.add(made, fault("lost", 1, "Notes/None.md", "[[No such page]]"))
            for day in range(10, 20):
                await side.add(made, fault(f"more {day}", day, zinc))
            reply = await side.asked(RECURRING)
            found = groups(reply)
            assert list(found) == [awl, zinc] and found[awl]["settled_count"] == 1 and found[zinc]["open_count"] == 13
            assert len(found[zinc]["open_rows"]) == 8 and len(found[zinc]["latest_open_rows"]) == 2
            assert reply["metadata"][RECURRING] == {
                "unlinked": [{"collection": made, "count": 3, "latest": reply["metadata"][RECURRING]["unlinked"][0]["latest"]}]}
            # The page that a row links and that forms no group decided that the row is alone.
            served = await asyncio.to_thread(side.ask, {"categories": [RECURRING]})
            assert {made, zinc, awl, fine} <= {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert side.told == {"served": 4}


def test_a_streak_counts_the_rows_after_the_last_settled_one(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": diagnosis("Zinc"), "Notes/Awl.md": diagnosis("Awl")})
            zinc, awl = side.path("Notes/Zinc.md"), side.path("Notes/Awl.md")
            made = await side.create(faults(binding=BINDING.replace("settle: row", "settle: streak").replace("threshold: 3", "threshold: 2")))
            for name, day, state in (("a", 1, "open"), ("b", 2, "open"), ("z", 3, "failed"), ("c", 3, "mended")):
                await side.add(made, fault(name, day, zinc, state=state))
            # On one day the settled row closes the others, whatever their names are.
            assert groups(await side.asked(RECURRING)) == {}
            await side.add(made, fault("d", 4, zinc))
            assert groups(await side.asked(RECURRING)) == {}
            await side.add(made, fault("e", 4, zinc))
            await side.add(made, fault("late", 1, zinc))
            await side.add(made, fault("f", None, awl, state="mended"))
            await side.add(made, fault("g", None, awl))
            await side.add(made, fault("h", 7, awl))
            await side.add(made, fault("i", 7, awl))
            found = groups(await side.asked(RECURRING))
            assert found[zinc]["regressed"] is True and found[zinc]["open_count"] == 2
            assert (found[awl]["open_count"], found[awl]["latest_settled"]) == (2, None)

    asyncio.run(scenario())
    assert side.told == {"served": 3}


#: Each way to name one page, by what the link writes. `{at}` is the path of the page without its ending.
SPELLED = (
    "{at}.md", "{at}", "[[{at}]]", "[[{at}|the glue]]", "[[{at}#Why the glue fails]]", " [[ {at} ]] ", "exomem://memory/{id}",
    "evermatter://memory/{id}", "[[Slow glue]]", "slow GLUE", "Slow glue#part|x", "Notes/Dry/Bench", "Notes/Dry/Bench.md",
)
#: What names no page, for all that it nearly does.
UNNAMED = (
    # The name of a file alone is no title.
    "Bench", "[[Bench]]", "Notes/Dry/bench.md", "notes/dry/Bench", "Notes/Dry", "Slow  glue two", "#part", "[[]]", "|x",
    "evermatter://memory/none", "Notes/Dry/Plan.txt", "Notes/v1.2", "Slow glue.md.md",
)


def test_a_link_names_the_page_that_python_opens(side):
    async def scenario():
        async with serving():
            page = side.path("Notes/Dry/Bench.md")
            at = page.removesuffix(".md")
            made = await side.create(faults(binding=BINDING.replace("threshold: 3", "threshold: 2")))
            # A save writes a link that names a page as its path, so the rows come before the pages.
            for number, link in enumerate(SPELLED):
                await side.add(made, fault(f"named {number}", 1 + number, link.format(at=at, id=key(0xE1))))
            for number, link in enumerate(UNNAMED):
                await side.add(made, fault(f"unnamed {number}", 1 + number, link))
            # A title in the other Unicode form, and in another letter case.
            await side.add(made, fault("composed", 1, "[[CAF\u00c9]]"))
            await side.add(made, fault("decomposed", 1, "[[Cafe\u0301]]"))
            await side.write({"Notes/Dry/Bench.md": diagnosis("Slow glue", number=0xE1), "Notes/v1.2.md": diagnosis("Point"),
                              "Notes/Caf\u00e9.md": diagnosis("Caf\u00e9"), "Notes/Slow.md": diagnosis("Slow glue two", "insight")})
            await settled(side)
            (side.root / page).with_name("Plan.txt").write_text("x")
            reply = await side.asked(RECURRING)
            assert groups(reply)[page]["open_count"] == len(SPELLED)
            assert reply["metadata"][RECURRING]["unlinked"][0]["count"] in {len(UNNAMED), len(UNNAMED) + 1}

    asyncio.run(scenario())
    assert side.told == {"served": 1}


def test_a_link_that_only_python_follows_goes_back(side):
    links = ("/Notes/Bench.md", "Notes/../Notes/Bench.md", "Notes\\Bench.md", f"evermatter://memory/{UNKNOWN}",
             "evermatter://vault/Notes/Bench.md", "abcdefg.abcd", "[[chisels]]", UNKNOWN)

    async def scenario():
        async with serving():
            made = await side.create(faults())
            twice = await side.create(faults(TWIN, "Doubles", binding=""), fault("two", 2, "[[Twice]]"))
            await side.write({"Notes/Bench.md": diagnosis("Bench"), "Notes/One.md": diagnosis("Twice"), "Notes/Two.md": diagnosis("Twice")})
            await settled(side)
            row = await side.add(made, fault("one", 1, side.path("Notes/Bench.md")))
            assert row
            await side.asked(RECURRING)
            for at, link in enumerate(links):
                own = await side.create(faults(key(0xF0 + at), f"Odd {at}"), fault("odd", 2, link))
                await side.refused({"categories": [RECURRING]}, "name_unresolved")
                await side.revise(own, faults(key(0xF0 + at), f"Odd {at}", binding=""))
            await side.asked(RECURRING)
            # Python asks which of two pages with one title still speaks.
            await side.revise(twice, faults(TWIN, "Doubles"))
            await side.refused({"categories": [RECURRING]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "name_unresolved": len(links), "page_unported": 1}


def test_a_page_forms_a_group_by_what_its_header_says(side):
    target = 'target: {type: [failure], project: [Bench, "Caf\u00e9"], tags: [glues, "Stra\u00dfe", "\uff21wl", 7, true], category: "Wood Work"}'
    whole = "category: wood_works\n"
    pages = {
        "Tag": ("project: bench\ntags: [glue]", True), "Text tag": ("project: bench\ntags: Glue", True),
        "Many": ("projects:\n- none\n- [' BENCH ']\ntags: [x, STRASSE]", True), "Nested": ("project: [[bench]]\ntags: [awls]", True),
        "Wide": ("project: Cafe\u0301\ntags: [\uff41\uff57\uff4c]", True), "Number": ("project: bench\ntags: [7]", True),
        "Truth": ("project: bench\ntags: [yes]", True), "Other tag": ("project: bench\ntags: [paint, 2026-01-02, {a: b}]", False),
        "No project": ("tags: [glue]", False), "Untrue": ("project: no\ntags: [glue]", False), "Empty": ("project: bench\ntags:", False),
        "Below a line": ("project: bench\ntags:\n\n  - glue", True),
    }

    async def scenario():
        async with serving():
            await side.write({f"Notes/{name}.md": diagnosis(None if "a" in name else name, more=f"{whole}{more}\n")
                              for name, (more, _) in pages.items()})
            await side.write({"Notes/Kind.md": diagnosis("Kind", "insight", more=f"{whole}project: bench\ntags: [glue]\n"),
                              "Notes/Bare.md": "Nothing.", "Notes/Void.md": "", "Notes/Header.md": "---\ntype: failure\n---",
                              "Notes/No colon.md": "---\ntype: failure\njust words\nx: y\n---\n", "Notes/End.md": diagnosis("End", more=whole).rstrip()})
            names = [*pages, "Kind", "Bare", "Void", "Header", "End"]
            made = await side.create(faults(binding=BINDING.replace("target: {type: [failure]}", target).replace("threshold: 3", "threshold: 2")))
            for name in names:
                for turn in (1, 2):
                    await side.add(made, fault(f"{name} {turn}", turn, side.path(f"Notes/{name}.md")))
            reply = await side.asked(RECURRING)
            assert sorted(groups(reply)) == sorted(side.path(f"Notes/{name}.md") for name, (_, held) in pages.items() if held)

            # What only Python reads in a page that a row links.
            for text in (diagnosis("A", more="tags: 5\n"), diagnosis("A", more="tags: {a: b}\n"), diagnosis("A", more="a: &x 1\nb: *x\n"),
                         diagnosis("A", more="exomem_id: none\n")):
                await side.write({"Notes/Odd.md": text})
                row = await side.add(made, fault(f"odd {text}", 1, side.path("Notes/Odd.md")))
                assert row
                served = await asyncio.to_thread(side.ask, {"categories": [RECURRING]})
                assert (served.status, served.reason) == ("not_served", "page_unported"), text

    asyncio.run(scenario())
    assert side.told["served"] == 1


#: Each fault of a declaration that Python names.
FAULTY = [
    ("field: notes", "field: none_such"), ("    field: notes\n", ""), ("field: notes", "field: summary"), ("target: {type: [failure]}", "target: 5"),
    ("    target: {type: [failure]}\n", ""), ("target: {type: [failure]}", "target: {zeal: [a], colour: [b]}"),
    ("target: {type: [failure]}", "target: {type: 5}"), ("target: {type: [failure]}", "target: {type: ' '}"),
    ("target: {type: [failure]}", "target: {type: true}"), ("occurred: seen", "occurred: summary"), ("occurred: seen", "occurred: 7"),
    ("outcome: state", "outcome: summary"), ("outcome: state\n", "\n"), ("settled: [mended]", "settled: mended"),
    ("settled: [mended]", "settled: [zeal, mended, colour]"), ("settle: row", "settle: window"), ("  settle: row\n", ""),
    ("threshold: 3", "threshold: 1"), ("threshold: 3", "threshold: true"), ("threshold: 3", "threshold: '3'"), ("threshold: 3", "threshold:"),
    (BINDING, "recurrence: 5\n"), (BINDING, "recurrence: yes\n"), (BINDING.split("  occurred")[0], "recurrence:\n  group: none\n"),
]


@pytest.mark.parametrize("part", range(3))
def test_a_binding_that_cannot_be_evaluated_is_told(side, part):
    changes = FAULTY[part::3]

    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": diagnosis("Zinc")})
            rows = [fault(f"{day}", day, side.path("Notes/Zinc.md")) for day in range(1, 4)]
            # Without a threshold three rows are enough.
            await side.create(faults(TWIN, "Whole", BINDING.replace("  threshold: 3\n", "")), *rows)
            made = await side.create(faults(), *rows)
            for change in changes:
                assert change[0] in BINDING
                await side.revise(made, faults(binding=BINDING.replace(*change)))
                reply = await side.asked(RECURRING)
                [row] = reply["metadata"][RECURRING]["unevaluated"]
                assert row["collection"] == made and reply["metadata"]["coverage"] == {RECURRING: "unknown"}, change
                assert len(groups(reply)) == 1, change

    asyncio.run(scenario())
    assert side.told == {"served": len(changes)}


def test_a_binding_of_a_shape_that_only_python_shows_goes_back(side):
    async def scenario():
        async with serving():
            made = await side.create(faults(key(0xD9), "Log"))
            for change in (("target: {type: [failure]}", "target: {}"), ("target: {type: [failure]}", "target: {type: []}"),
                           ("target: {type: [failure]}", "target: {type: ['-']}"), ("settled: [mended]", "settled: {a: b}"),
                           ("settled: [mended]", "settled: [~]"), ("threshold: 3", "threshold: 2.5")):
                await side.revise(made, faults(key(0xD9), "Log", BINDING.replace(*change)))
                await side.refused({"categories": [RECURRING]}, "collection_shape")
            # A plan can declare one too, and the audit says that it counts nothing.
            await side.revise(made, faults(key(0xD9), "Log"))
            await side.create(plan(more="").replace("item_schema:", BINDING + "item_schema:"))
            [row] = (await side.asked(RECURRING))["metadata"][RECURRING]["unevaluated"]
            assert row["reason"] == "unsupported_profile"

    asyncio.run(scenario())
    assert side.told == {"collection_shape": 6, "served": 1}


def test_a_page_that_the_disk_holds_beside_the_store(side):
    """A row can link a page that no walk of the audit meets, and one whose file is gone."""
    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": diagnosis("Zinc"), "_archive/Old.md": diagnosis("Old")})
            hidden = side.root / side.managed / "Notes/.dot.md"
            hidden.write_text(diagnosis("Dot"))
            made = await side.create(faults(binding=BINDING.replace("threshold: 3", "threshold: 2")))
            for name in ("Notes/Zinc.md", "Notes/.dot.md", "_archive/Old.md"):
                for turn in (1, 2):
                    await side.add(made, fault(f"{name} {turn}", turn, side.path(name)))
            served = await asyncio.to_thread(side.ask, {"categories": [RECURRING]})
            if served.status == "served":
                assert len(groups(await side.asked(RECURRING))) == 3
            else:
                await side.refused({"categories": [RECURRING]}, "page_unported")
            # Python reads the header from the file, whatever the store holds.
            hidden.write_bytes(b"\xff" + diagnosis("Dot").encode())
            await side.refused({"categories": [RECURRING]}, "page_unported")
            hidden.unlink()
            (side.root / side.path("Notes/Zinc.md")).unlink()
            await side.refused({"categories": [RECURRING]}, "page_unported")

    asyncio.run(scenario())
    assert side.told["page_unported"] >= 2


# --- Pages that a collection declares as its own ------------------------------------------------

LAMPS, TIDES, PLANS, TOWERS, PARCELS = (key(0x100 + at) for at in (5, 4, 3, 2, 1))
CLAIM_FIELDS = """    subject: {type: string, required: true}
    kind: {type: enum, enum: [glass, wick, "yes"]}
    place: {type: string}
    count: {type: integer}
    tags: {type: array, items: {type: string}}
    sources: {type: array, items: {type: link}}
    near: {type: link}
"""
#: `terms` stands before `tags` in no declaration's favour: the signal sorts both.
LAMP_CLAIMS = "  terms: [lamp, lens, beacon]\n  tags: [dusk-watch]\n  match: {type: [failure], project: [lighthouse]}\n"


def claimed(ident: str = LAMPS, title: str = "Lamp faults", claims: str = LAMP_CLAIMS, natural: str = "subject", storage: str = SUMMARY) -> str:
    return manifest(ident, title, "records", natural, CLAIM_FIELDS, f"claims:\n{claims}" if claims else "", storage)


def stamp(when: dt.datetime) -> str:
    return when.isoformat().replace("+00:00", "Z")


def sight(title: str | None, number: int | None, *, kind: str = "failure", project: str | None = "lighthouse", tags: str = "[night]",
          when: str | None = None, body: str = "- [finding] The light went out #lens\n", more: str = "") -> str:
    """One page that an author saved some days ago."""
    lines = [f"type: {kind}", *([] if title is None else [f"title: {title}"]), *([] if number is None else [f"exomem_id: {key(number)}"]),
             *([] if project is None else [f"project: {project}"]), f"tags: {tags}", f"created: {ago(5) if when is None else when}"]
    return "---\n" + "\n".join(lines) + f"\n{more}---\n\n## Observations\n\n{body}"


def routes(reply: dict) -> dict[str, tuple]:
    """What is said of each page: its collection, the shared words and the proof."""
    return {finding["path"]: (finding["meta"]["collection"].split("/")[-2], finding["meta"]["matched_terms"], finding["meta"].get("matched_predicates"))
            for finding in reply["findings"] if finding["category"] == OBSERVATIONS and "observation_ref" in finding["meta"]}


def older(reply: dict) -> dict[str, dict]:
    return {finding["path"].split("/")[-2]: finding["meta"] for finding in reply["findings"]
            if finding["category"] == OBSERVATIONS and "count" in finding["meta"]}


@pytest.fixture
def seen(side, tmp_path):
    """The vault whose due state is a file that only the test writes."""
    side.due = tmp_path / "due" / ".due-state.json"
    side.due.parent.mkdir()
    return side


def test_a_page_goes_to_the_collection_that_declares_it(seen):
    """The table of `tests/test_declared_routing.py`, with more pages that nearly count."""
    evidence = lambda title, number, tag, text: (  # noqa: E731
        f"---\ntype: source\ntitle: {title}\nexomem_id: {key(number)}\ntags: [{tag}]\ncaptured: {ago(3)}\n---\n\n## Description\n\n{text}\n\n## Notes\n\ndrawing\n")
    pages = {
        "Notes/Failures/Went dark.md": (sight("Lamp went dark", 1), ("Lamp faults", ["lamp", "lens"], ["project:lighthouse", "type:failure"])),
        "Notes/Failures/Spring.md": (sight("Spring range", 2, project=None, kind="insight", tags="[tide-table]", body="- [tides] High water\n"),
                            ("Tide tables", ["table", "tide"], ["category:tide", "tags:tide-table"])),
        "Evidence/Scans/Tower.md": (evidence("Scan", 3, "tower-plans", "north wall drawing"),
                                    ("Tower plans", ["drawing"], ["tags:tower-plan", "type:source"])),
        "Notes/Failures/Japan.md": (sight("\u30ec\u30f3\u30ba\u306e\u6e05\u6383", 4, project=None, kind="insight", tags="[\u706f\u53f0]", body="x\n"),
                           ("\u706f\u53f0\u306e\u70b9\u691c", [], ["tags:\u706f\u53f0"])),
        # The page lost its project, and two words that the owner declared support the rest.
        "Notes/Failures/Silent.md": (sight("Beacon lens cracked", 5, project=None, body="x\n"), ("Lamp faults", ["beacon", "lens"], None)),
        "Notes/Failures/One word.md": (sight("Beacon flickers", 6, project=None, body="x\n"), None),
        "Notes/Failures/Other project.md": (sight("Beacon lens lamp cracked", 7, project="harbour-office"), None),
        "Notes/Failures/Other tags.md": (sight("Tide table for the harbour", 8, project=None, kind="insight", tags="[harbour]", body="- [tides] x\n"), None),
        "Notes/Failures/Other category.md": (sight("Tide table for the harbour", 9, project=None, kind="insight", tags="[tide-table]", body="- [costs] x\n"), None),
        "Notes/Failures/Shared words.md": (sight("Parcel courier delivery", 10, project=None, kind="insight", tags="[parcel, courier, delivery]"), None),
        # Without an identity, with a status that ended, outside the folders that count, and one that owes nothing.
        "Notes/Failures/Nameless.md": (sight("Lamp lens", None), None),
        "Notes/Failures/Ended.md": (sight("Lamp lens", 12, more="status: superseded\n"), None),
        "Sources/Lamp.md": (sight("Lamp lens", 13), None),
        "Notes/Failures/Dateless.md": (sight("Lamp lens", 14, when='""'), None),
        "Notes/Failures/Empty.md": ("", None),
        "Notes/Failures/Bare.md": ("no line end", None),
        "Notes/Failures/Header.md": (sight("Lamp header", 15).split("\n\n## ")[0], ("Lamp faults", ["lamp"], ["project:lighthouse", "type:failure"])),
    }

    async def scenario():
        async with serving():
            reply = await seen.asked(OBSERVATIONS)
            assert reply["findings"] == [] and "metadata" not in reply
            await seen.write({path: text for path, (text, _found) in pages.items()})
            assert routes(await seen.asked(OBSERVATIONS)) == {}
            lamps = await seen.create(claimed())
            await seen.create(claimed(TIDES, "Tide tables", "  terms: [tide, table, harbour]\n  match: {category: [tides], tags: [tide-table]}\n"))
            await seen.create(claimed(PLANS, "Tower plans", "  terms: [drawing]\n  match: {type: [source], tags: [tower-plans]}\n"))
            await seen.create(claimed(TOWERS, "\u706f\u53f0\u306e\u70b9\u691c", "  terms: [\u70b9\u691c]\n  match: {tags: [\u706f\u53f0]}\n"))
            await seen.create(claimed(PARCELS, "Parcels", "  terms: [parcel, courier, delivery, lamp, lens, harbour]\n"))
            await settled(seen)
            reply = await seen.asked(OBSERVATIONS)
            assert routes(reply) == {seen.path(path): found for path, (_text, found) in pages.items() if found}
            assert [finding["path"] for finding in reply["findings"]] == sorted(routes(reply))
            # A collection that ended takes no page.
            await seen.revise(lamps, claimed().replace("lifecycle: active", "lifecycle: archived"))
            assert "Lamp faults" not in {row[0] for row in routes(await seen.asked(OBSERVATIONS)).values()}

    asyncio.run(scenario())
    assert seen.told == {"served": 4}


def test_a_record_reflects_a_page_by_a_link_or_by_its_key(seen):
    """Each page is named by its own row. The rows beside them nearly name one."""
    ways = {
        "By path": lambda at, ref: {"sources": [f"{at}.md"]}, "By stem": lambda at, ref: {"near": at},
        "By link": lambda at, ref: {"sources": ["[[Other]]", f"[[{at}|the page]]"]},
        "By id": lambda at, ref: {"sources": [ref]}, "By old id": lambda at, ref: {"near": context_refs.stored(ref)},
        "By case": lambda at, ref: {"near": f"[[{at[:-7]}{at[-7:].upper()}]]"}, "By slash": lambda at, ref: {"near": at.replace("/", "\\")},
        "By artifact": lambda at, ref: {"sources": ["Evidence/Scans/horn.txt"]},
        "By key": lambda at, ref: {"subject": "\uff2c\uff41\uff4d\uff50"},
    }
    nearly = ({"subject": "lamp lens"}, {"subject": "9", "place": "lamp"}, {"subject": "8", "near": "Notes/By"}, {"subject": "7", "tags": ["lamp"]},
              {"subject": "6", "sources": [f"evermatter://memory/{UNKNOWN}", "[[Notes/Failures/By path 2]]"]})

    async def scenario():
        async with serving():
            made = await seen.create(claimed(), *nearly)
            pages = {}
            for at, name in enumerate(ways):
                title = "Lamp" if name == "By key" else "Lens"
                more = "governance_companion: {artifact_path: Evidence/Scans/horn.txt}\n" if name == "By artifact" else ""
                pages[f"Notes/Failures/{name}.md"] = sight(f"{title} {at}", 0x20 + at, more=more, body="x\n")
            await seen.write(pages)
            await settled(seen)
            assert len(routes(await seen.asked(OBSERVATIONS))) == len(ways)
            for at, (name, way) in enumerate(ways.items()):
                row = {"subject": f"row {at}", **way(seen.path(f"Notes/Failures/{name}"), f"evermatter://memory/{key(0x20 + at)}")}
                await seen.add(made, row)
                await settled(seen)
                left = routes(await seen.asked(OBSERVATIONS))
                assert seen.path(f"Notes/Failures/{name}.md") not in left and len(left) == len(ways) - 1 - at, (name, list(left))
            served = await asyncio.to_thread(seen.ask, {"categories": [OBSERVATIONS]})
            assert made in {record["path"] for record in served.records}

    asyncio.run(scenario())
    assert seen.told == {"served": len(ways) + 1}


def test_the_moment_of_a_page_decides_whether_it_counts_alone_with_others_or_not(seen):
    seen.now = now = dt.datetime(2026, 5, 20, 10, 30, 15, 250_000, tzinfo=dt.UTC)
    bound = (now - dt.timedelta(days=90)).replace(microsecond=0)
    second = dt.timedelta(seconds=1)
    alone = {
        # The clock has a fraction of a second, and no page has one.
        "Just inside": stamp(bound + second), "This second": stamp(now.replace(microsecond=0)), "Day": "2026-05-01", "Quoted": '"2026-05-01"',
        "Spaced": '" 2026-05-01 08:09 "', "Zone": "2026-05-20T12:30:15+02:00", "Naive": "2026-05-20 10:30:15", "Basic": '"20260501T0809+0100"',
        "Week": '"2026-W18-5"', "Fraction": "2026-05-20T10:30:15.900000Z",
    }
    grouped = {"At the bound": stamp(bound), "Just outside": stamp(bound - second), "Long ago": "2019-01-01"}
    never = {"Next second": stamp(now.replace(microsecond=0) + second), "Tomorrow": "2026-05-21", "Zone ahead": "2026-05-20T10:30:16+00:00",
             "No date": "soon", "A number": "20260501", "A list": "[2026-05-01]"}

    async def scenario():
        async with serving():
            await seen.create(claimed())
            pages = {f"Notes/Failures/{name}.md": sight(f"Lamp {name}", at, when=when, body="x\n") for at, (name, when) in enumerate({**alone, **grouped, **never}.items(), 0x30)}
            # The largest of three dates counts, whatever stands first.
            pages["Notes/Failures/Updated.md"] = sight("Lamp again", 0x60, when="2019-01-01", more="updated: 2026-05-02\ncaptured: 2020-01-01\n")
            pages["Notes/Failures/Captured.md"] = sight("Lamp first", 0x61, when="2019-01-01", more="captured: 2026-06-01\n")
            await seen.write(pages)
            await settled(seen)
            reply = await seen.asked(OBSERVATIONS)
            assert set(routes(reply)) == {seen.path(f"Notes/Failures/{name}.md") for name in (*alone, "Updated")}
            [group] = older(reply).values()
            assert (group["count"], group["truncated"], group["due_since"]) == (len(grouped), False, "0001-01-01")
            assert group["refs"][0] == f"evermatter://memory/{key(0x30 + len(alone) + 2)}"
            due = {finding["path"].split("/")[-1]: finding["meta"].get("due_since") for finding in reply["findings"]}
            assert due["Zone.md"] == "2026-05-21T10:30:15+00:00" and due["Day.md"] == "2026-05-02T00:00:00+00:00"
            # A quarter of a second earlier the last page inside is still inside, and the one at the bound too.
            seen.now = bound + dt.timedelta(days=90)
            assert older(await seen.asked(OBSERVATIONS))["Lamp faults"]["count"] == len(grouped) - 1
            seen.now -= dt.timedelta(microseconds=1)
            assert "Notes/Failures/This second.md" not in {path.removeprefix(seen.managed) for path in routes(await seen.asked(OBSERVATIONS))}
            await seen.write({"Notes/Failures/Odd.md": sight("Lamp odd", 0x62, when='"2026-05-01T24:00"')})
            await seen.refused({"categories": [OBSERVATIONS]}, "page_unported")

    asyncio.run(scenario())
    assert seen.told == {"served": 3, "page_unported": 1}


def test_a_page_of_evidence_is_read_by_one_section(seen):
    head = "---\ntype: source\ntitle: Scan\nexomem_id: {id}\nproject: lighthouse\ncaptured: {when}\n---\n"
    texts = {
        "Plain": ("## Description\n\nlamp and beacon\n\n## Notes\n\nlens\n", ["beacon", "lamp"]),
        "Blank lines": ("text\n\n## Description  \t\n\n \n  lamp\nbeacon", ["beacon", "lamp"]),
        "Second": ("## Descriptions\n\nlens\n\n## Description\nlamp beacon\n### Part\nlens\n## End\n", ["beacon", "lamp", "lens"]),
        "Empty": ("## Description\n\n## Notes\n\nlamp beacon\n", None),
        "No end": ("lamp\n\n## Description", None), "Inline": ("see ## Description\n\nlamp beacon\n", None),
        "Units": ("## Observations\n\n- [finding] It is dark #lamp #beacon\n", None),
        "One": ("## Description\n\nlamp\n", None), "Returns": ("## Description\r\n\r\nlamp beacon\r\n\r\n## Notes\r\n", ["beacon", "lamp"]),
    }

    async def scenario():
        async with serving():
            # Every page holds the project alone, so two declared words have to stand in the section.
            await seen.create(claimed(claims="  terms: [lamp, lens, beacon]\n  match: {project: [lighthouse], tags: [fog]}\n"))
            await seen.write({f"Evidence/Scans/{name}.md": head.format(id=key(0x70 + at), when=ago(2)) + text for at, (name, (text, _)) in enumerate(texts.items())})
            found = routes(await seen.asked(OBSERVATIONS))
            assert found == {seen.path(f"Evidence/Scans/{name}.md"): ("Lamp faults", words, None) for name, (_, words) in texts.items() if words}

    asyncio.run(scenario())
    assert seen.told == {"served": 1}


def test_words_and_values_compare_in_their_wide_form(seen):
    """A decomposed accent, full-width letters, a sharp s, and values that are no text."""
    pages = {
        "Accent": sight("Cafe\u0301 rust", 1, kind="failure", project="cafe\u0301", body="x\n"),
        "Wide": sight("\uff23\uff21\uff26\u00c9 rust", 2, project="\uff23\uff21\uff26\u00c9", body="x\n"),
        "Sharp": sight("Stra\u00dfe", 3, project="Caf\u00e9", tags="[STRASSE, 7, yes, 2.50, null]", body="- [finding] x #\u00fcber\n"),
        "Several": sight("Rust", 4, project="[other, CAF\u00c9]", kind="[insight, Failures]", body="x\n"),
        "Listed": sight("Rust", 5, project=None, more="projects:\n- none\n\n- caf\u00e9\n", body="x\n"),
        "Nested": sight("Rust", 6, project="[[caf\u00e9]]", body="x\n"),
        "One tag": sight("Rust", 7, project="caf\u00e9", tags="strasse", body="x\n"),
        "No facet": sight("Rust", 8, project="yes", tags="[other]", body="x\n"),
    }

    async def scenario():
        async with serving():
            await seen.create(claimed(claims="  terms: [\"caf\u00e9\", rust, strasse, \"\u00dcBER\"]\n  match: {project: [\"Caf\u00e9\"], type: [failures]}\n"))
            await seen.write({f"Notes/Failures/{name}.md": text for name, text in pages.items()})
            await settled(seen)
            found = {path.split("/")[-1].removesuffix(".md"): row for path, row in routes(await seen.asked(OBSERVATIONS)).items()}
            assert set(found) == {"Accent", "Wide", "Sharp", "Several", "Listed", "One tag"}, found
            assert found["Sharp"][1] == ["strasse", "\u00fcber"] and found["Wide"][1] == ["caf\u00e9", "rust"]
            assert found["Accent"][2] == ["project:caf\u00e9", "type:failure"]
            # A header that Python reads by its lenient rules, and one whose type is no text.
            await seen.write({"Notes/Failures/Anchor.md": sight("&a Lamp", 0x40, more="also: *a\n")})
            await seen.same({"categories": [OBSERVATIONS]}, ("page_unported",))
            await seen.write({"Notes/Failures/Anchor.md": "gone\n", "Notes/Failures/Colon.md": sight("Lamp", 0x41, more="a line of words\n")})
            await seen.refused({"categories": [OBSERVATIONS]}, "page_unported")

    asyncio.run(scenario())
    assert seen.told["page_unported"] >= 1


def test_the_values_that_rows_repeat_are_words_of_the_collection(seen):
    async def scenario():
        async with serving():
            first = await seen.create(claimed(claims="  terms: [glue]\n  match: {type: [failure]}\n"))
            second = await seen.create(claimed(TIDES, "Tide tables", "  terms: [glue]\n  match: {type: [failure]}\n"))
            await seen.write({"Notes/Failures/Oak.md": sight("Oak shelf glue snapshot", 1, body="- [finding] x #Wick\n")})
            await settled(seen)
            # Two collections that hold as much of the page: neither gets it.
            assert routes(await seen.asked(OBSERVATIONS)) == {}
            words = lambda: seen.asked(OBSERVATIONS)  # noqa: E731
            await seen.add(first, {"subject": "a", "place": "Oak"})
            assert routes(await words()) == {}
            await seen.add(first, {"subject": "b", "place": " oak "})
            page = seen.path("Notes/Failures/Oak.md")
            assert routes(await words())[page][:2] == ("Lamp faults", ["glue", "oak"])
            # A row that repeats a value by itself counts once; words of breadth never count.
            await seen.add(second, {"subject": "a", "tags": ["shelf", "Shelves", "shelf"], "place": "snapshot"})
            await seen.add(second, {"subject": "b", "tags": ["wick"], "place": "snapshot", "kind": "wick"})
            assert routes(await words())[page][0] == "Lamp faults"
            await seen.add(second, {"subject": "c", "tags": ["shelf"], "kind": "wick"})
            assert routes(await words())[page][:2] == ("Tide tables", ["glue", "shelf", "wick"])
            # A field with more values than a vocabulary has says nothing.
            for at in range(12):
                await seen.add(first, {"subject": f"p{at}", "place": f"place{at}"})
            await seen.revise(second, claimed(TIDES, "Tide tables", "  terms: [nothing]\n  match: {type: [insight]}\n"))
            assert routes(await words())[page][:2] == ("Lamp faults", ["glue"])

    asyncio.run(scenario())
    assert seen.told == {"served": 6}


# --- The look back over older pages -------------------------------------------------------------


def projection(entries: dict | None = None, cursors: dict | None = None, **more) -> dict:
    return {"version": due_state.SCHEMA_VERSION, "computed_on": ago(0), "categories": {OBSERVATIONS: entries or {}},
            **({} if cursors is None else {"backfill_cursors": cursors}), **more}


def row(component: dict) -> dict:
    return {"path": "x", "ref": "y", "due_since": ago(1), "component": component}


def test_older_pages_are_told_together_and_the_scan_goes_on_where_it_stopped(seen, monkeypatch):
    names = [f"Lamp {at:02d}" for at in (7, 3, 11, 1, 9, 5, 2, 10, 4, 8, 6)]
    asked = {"categories": [OBSERVATIONS]}

    async def scenario():
        async with serving():
            lamps = await seen.create(claimed())
            pages = {f"Notes/Failures/{name}.md": sight(name, 0x20 + at, when=ago(200 + at), body="x\n") for at, name in enumerate(names)}
            # A part of a declaration joins no group, and a page of another project is not even read.
            pages["Notes/Failures/A part.md"] = sight("Lamp lens beacon", 0x50, project=None, when=ago(300), body="x\n")
            pages["Notes/Failures/A stranger.md"] = sight("Lamp lens beacon", 0x51, project="harbour", when=ago(300), body="x\n")
            await seen.write(pages)
            await settled(seen)
            group = older(await seen.asked(OBSERVATIONS))["Lamp faults"]
            assert (group["count"], len(group["refs"]), group["truncated"]) == (11, 8, False)
            assert group["refs"][0].endswith(key(0x20 + 10))
            served = await asyncio.to_thread(seen.ask, asked)
            assert {seen.path(f"Notes/Failures/{name}.md") for name in names} <= {record["path"] for record in served.records}

            # Python writes what a pass found. The next one reads it.
            monkeypatch.setattr(audit, "BACKFILL_MAX_PAGES", 4)
            counts = []
            for _turn in range(4):
                group = older(await seen.asked(OBSERVATIONS))["Lamp faults"]
                counts.append((group["count"], group["truncated"]))
                await asyncio.to_thread(compute, seen)
            assert counts == [(4, True), (8, True), (11, False), (11, True)], counts

            # One record settles a page that an earlier pass found, by a link and never by a word alone.
            await seen.add(lamps, {"subject": "lamp", "place": "x"})
            before = older(await seen.asked(OBSERVATIONS))["Lamp faults"]["count"]
            await seen.add(lamps, {"subject": "one", "sources": [seen.path("Notes/Failures/Lamp 11.md")]})
            assert older(await seen.asked(OBSERVATIONS))["Lamp faults"]["count"] == before - 1

            saved = json.loads(seen.due.read_text())
            [(path, bucket)] = saved["categories"][OBSERVATIONS].items()
            component = bucket["open"][0]["component"]
            for change in ({"rule": "words"}, {"claims_signal": "other"}, {"kind": "other"}, {"collection": "Records/None/_collection.md"},
                           {"pages": [{**page, "ref": f"exomem://memory/{UNKNOWN}"} for page in component["pages"]]},
                           {"pages": [{**page, "ref": context_refs.stored(page["ref"])} for page in component["pages"]]},
                           {"pages": [*component["pages"], {"path": "Notes/Failures/Gone.md", "ref": "x"}]}):
                changed = {**saved, "categories": {**saved["categories"], OBSERVATIONS: {path: {"open": [{**bucket["open"][0], "component": {**component, **change}}]}}}}
                seen.due.write_text(json.dumps(changed))
                await seen.asked(OBSERVATIONS)
            for cursors in ({}, None, [], {key_: seen.path("Notes/Failures/Lamp 05.md") for key_ in saved["backfill_cursors"]},
                            dict.fromkeys(saved["backfill_cursors"], 5), dict.fromkeys(saved["backfill_cursors"], "~")):
                seen.due.write_text(json.dumps({**saved, "backfill_cursors": cursors}))
                await seen.asked(OBSERVATIONS)
            # New claims ask again from the first page, and there the row with the word as its key answers for each.
            await seen.revise(lamps, claimed(claims=LAMP_CLAIMS.replace("beacon", "horn")))
            assert older(await seen.asked(OBSERVATIONS)) == {}

    asyncio.run(scenario())
    assert set(seen.told) == {"served"} and seen.told["served"] == 21


def compute(side) -> None:
    """Write the due state that Python makes of the vault (`due_state.compute`), as a pass of the service does."""
    with side.reading():
        cursors: dict = {}
        pages = audit._parse_all(side.root / side.managed, side.root)
        found = audit._check_unreflected_observations(side.root, pages, retain_reflected=True, cursors_out=cursors)
        entries = {finding.path: {"open": [row(dict(finding.component))], "pending": []} for finding in found}
        side.due.write_text(json.dumps(projection(entries, cursors)))


def test_an_older_page_that_has_an_entry_counts_as_a_new_one(seen):
    async def scenario():
        async with serving():
            await seen.create(claimed())
            await seen.write({f"Notes/Failures/{name}.md": sight(f"Lamp {name}", at, when=ago(400), body="x\n") for at, name in enumerate(("Old", "Older", "Oldest"), 1)})
            await settled(seen)
            assert older(await seen.asked(OBSERVATIONS))["Lamp faults"]["count"] == 3
            entry = {"collection": "x", "observation_ref": f"evermatter://memory/{key(1)}"}
            other = {"collection": "x", "observation_ref": f"exomem://memory/{key(2)}"}
            seen.due.write_text(json.dumps(projection({"a": {"open": [row(entry), {"path": "x"}, 5], "pending": []}, "b": {"pending": [row(other)]}, "c": {}})))
            reply = await seen.asked(OBSERVATIONS)
            assert set(routes(reply)) == {seen.path("Notes/Failures/Old.md"), seen.path("Notes/Failures/Older.md")} and older(reply)["Lamp faults"]["count"] == 1

    asyncio.run(scenario())
    assert seen.told == {"served": 2}


def test_a_due_state_that_cannot_be_trusted_leaves_the_audit_to_python(seen):
    asked = {"categories": [OBSERVATIONS]}
    side_file = seen.due.with_name(due_state.SIDE_FILENAME)
    whole = projection()

    async def scenario():
        async with serving():
            await seen.create(claimed())
            await seen.write({"Notes/Failures/Lamp.md": sight("Lamp", 1)})
            await settled(seen)
            faults = [b"", b"{", b"[]", b"\xff", json.dumps({**whole, "version": due_state.SCHEMA_VERSION - 1}).encode(), json.dumps({**whole, "categories": []}).encode(),
                      json.dumps({**whole, due_state._SIDE_KEY: [due_state.SIDE_FAMILY]}).encode()]
            for fault_ in faults:
                seen.due.write_bytes(fault_)
                await seen.refused(asked, "due_state_behind")
            side_file.write_text(json.dumps({"version": 1, "entries": {}}))
            await seen.refused(asked, "due_state_behind")
            side_file.write_text(json.dumps({"version": due_state.SCHEMA_VERSION, "entries": {"a": {"open": []}}}))
            assert len(routes(await seen.asked(OBSERVATIONS))) == 1
            real = seen.due.rename(seen.due.with_name("real.json"))
            seen.due.symlink_to(real)
            await seen.refused(asked, "due_state_behind")
            # The other checks do not read it.
            await seen.asked(OUTCOMES)

    asyncio.run(scenario())
    assert seen.told == {"due_state_behind": 9, "served": 2}


def test_the_due_state_of_the_service_itself(side):
    """Python reads what the service holds in memory, and the engine its file."""
    async def scenario():
        async with serving():
            await side.create(claimed())
            await side.write({"Notes/Failures/Lamp.md": sight("Lamp", 1), "Notes/Failures/Old.md": sight("Lamp old", 2, when=ago(300))})
            await settled(side)
            await asyncio.to_thread(due_state.reconcile, side.root)
            reply = await side.asked(OBSERVATIONS)
            assert len(routes(reply)) == 1 and older(reply)["Lamp faults"]["count"] == 1
            behind = lambda sent: {**sent, "audit": {**sent["audit"], "outcomes": {**sent["audit"]["outcomes"], "observations": {  # noqa: E731
                **sent["audit"]["outcomes"]["observations"], "tracked": {**sent["audit"]["outcomes"]["observations"]["tracked"], "is_behind": True}}}}}
            await side.refused({"categories": [OBSERVATIONS]}, "due_state_behind", state=behind)

            # The queue has something that its file does not have yet, and a door has no queue to ask.
            tracked = lambda: read_engine_audit_outcomes_state.outcomes_state(side.root)["observations"]["tracked"]["is_behind"]  # noqa: E731
            with pytest.MonkeyPatch.context() as patch:
                token, payload = due_state_queue.payload(side.root)
                assert payload["categories"][OBSERVATIONS] and not tracked()
                patch.setattr(due_state_queue, "payload", lambda _root: (token, {**payload, "categories": {}}))
                assert tracked()
                patch.setattr(due_state_queue, "payload", lambda _root: (token, {**payload, "backfill_cursors": {"x": "y"}}))
                assert tracked()
                patch.setattr(due_state_queue, "payload", lambda _root: due_state_queue.NOT_HELD)
                assert not tracked()
                patch.setattr(read_door, "_dispatcher", print)
                assert tracked()

    asyncio.run(scenario())
    assert side.told == {"served": 1, "due_state_behind": 1}


def test_pages_beside_the_store_and_pages_that_wait(seen):
    asked = {"categories": [OBSERVATIONS]}

    async def scenario():
        async with serving():
            await seen.create(claimed())
            await seen.write({"Notes/Failures/Lamp.md": sight("Lamp", 1)})
            await settled(seen)
            # A page of evidence is read by its text, so one that only the disk has can be answered.
            loose = seen.root / seen.path("Evidence/Scans/Loose.md")
            loose.parent.mkdir(parents=True, exist_ok=True)
            loose.write_text(sight("Lamp loose", 2) + "\n## Description\n\nbeacon\n")
            await seen.same(asked, ("page_unported", "derivation_behind"))
            loose.write_bytes(b"---\ntitle: \xff\n---\n")
            await seen.same(asked)
            loose.unlink()
            with seen.reading():
                pass
            seen.sql("UPDATE pages SET structure_json = NULL WHERE path = ?", seen.path("Notes/Failures/Lamp.md"))
            await seen.refused(asked, "derivation_behind")

    asyncio.run(scenario())
    assert seen.told["served"] >= 1 and seen.told["derivation_behind"] >= 1


def test_a_declaration_that_the_engine_does_not_read_goes_back(seen):
    asked = {"categories": [OBSERVATIONS]}

    async def scenario():
        async with serving():
            await seen.create(claimed())
            await seen.write({"Notes/Failures/Lamp.md": sight("Lamp", 1)})
            await settled(seen)
            await seen.same(asked)

            def rules(**change):
                def state(sent: dict) -> dict:
                    part = sent["audit"]["outcomes"]
                    claims = {**part["observations"]["claims"], **change}
                    return {**sent, "audit": {**sent["audit"], "outcomes": {**part, "observations": {**part["observations"], "claims": claims}}}}
                return state
            await seen.refused(asked, "collection_shape", state=rules(lists=["tags"]))
            await seen.refused(asked, "collection_shape", state=rules(most_words=1))
            await seen.refused(asked, "collection_shape", state=rules(most_values=0))
            loose = seen.root / seen.path("Records/Loose/_collection.md")
            loose.parent.mkdir(parents=True)
            loose.write_text(claimed(TWIN, "Loose", storage=FILES))
            await seen.refused(asked, "file_mode")

    asyncio.run(scenario())
    assert seen.told == {"served": 1, "collection_shape": 3, "file_mode": 1}


def test_a_drawn_vault_gives_the_same_reply(seen):
    """Pages, rows and declarations in combinations that no other case names."""
    chance = random.Random(11)
    words = ("lamp", "Lenses", "beacon", "fog", "oak", "Glue", "shelf", "tide")
    some = lambda items, most: chance.sample(items, chance.randint(0, most))  # noqa: E731
    kinds, projects = ("failure", "insight", "source"), ("lighthouse", "harbour", "loft")

    async def scenario():
        async with serving():
            made = []
            for at in range(5):
                match = {key_: chance.sample(values, chance.randint(1, 2)) for key_, values in
                         (("type", kinds), ("project", projects), ("tags", words), ("category", ("finding", "decision"))) if chance.random() < 0.5}
                match = match or {"type": ["failure"]}
                text = f"  terms: [{', '.join(some(words, 4))}]\n  match: {{{', '.join(f'{name}: [{chr(44).join(values)}]' for name, values in match.items())}}}\n"
                made.append(await seen.create(claimed(key(0x200 - at), f"List {at}", text)))
            pages = {}
            for at in range(60):
                body = "".join(f"- [{chance.choice(('finding', 'decision', 'tide'))}] It is so #{chance.choice(words)}\n" for _ in range(chance.randint(0, 2)))
                pages[f"Notes/Failures/Page {chance.random():.6f}.md"] = sight(
                    " ".join(some(words, 3)) or "Nothing", 0x300 + at, kind=chance.choice(kinds), project=chance.choice((None, *projects)),
                    tags=f"[{', '.join(some(words, 2))}]", when=ago(chance.choice((1, 30, 89, 92, 400))), body=body or "x\n")
            await seen.write(pages)
            await settled(seen)
            names = list(pages)
            for collection in made:
                for at, word in enumerate(chance.sample(words, 4)):
                    await seen.add(collection, {"subject": f"{word} {at}" if chance.random() < 0.7 else word,
                                                "place": chance.choice(words), "tags": some(words, 2), "sources": [seen.path(name) for name in some(names, 4)]})
            reply = await seen.asked(OBSERVATIONS)
            assert len(routes(reply)) > 5 and len(older(reply)) > 1
            await asyncio.to_thread(compute, seen)
            await seen.asked(OBSERVATIONS)

    asyncio.run(scenario())
    assert seen.told == {"served": 2}


def test_the_checks_of_outcomes_answer_beside_each_other_and_beside_another_group(side):
    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": diagnosis("Zinc"), "Notes/Over.md": trial(ago(50), "3")})
            await side.create(plan(), {**OPEN, "title": "Awl"})
            await side.create(events(), event("Awl"))
            await side.create(faults(), *(fault(f"{day}", day, side.path("Notes/Zinc.md")) for day in (1, 2, 3)))
            reply = await side.asked(OUTCOMES, RECURRING)
            assert list(reply["summary"]) == [OUTCOMES, RECURRING]
            assert set((await side.asked(RECURRING, EXPERIMENTS))["summary"]) == {RECURRING, EXPERIMENTS}
            await side.create(claimed())
            await side.write({"Notes/Failures/Lamp.md": sight("Lamp", 1)})
            await settled(side)
            await asyncio.to_thread(due_state.reconcile, side.root)
            assert list((await side.asked(OBSERVATIONS, RECURRING, OUTCOMES))["summary"]) == [OUTCOMES, RECURRING, OBSERVATIONS]
            assert set((await side.asked(OBSERVATIONS, EXPERIMENTS))["summary"]) == {OBSERVATIONS, EXPERIMENTS}

    asyncio.run(scenario())
    assert side.told == {"served": 4}


# --- What the engine leaves to Python ---------------------------------------------------------


def test_what_the_engine_does_not_read_stays_with_python(side):
    asked = {"categories": [OUTCOMES]}

    async def scenario():
        async with serving():
            await side.create(plan(), {**OPEN, "title": "Awl"})
            await side.create(events(), event("Awl"))
            await side.same(asked)

            def held(**change):
                def state(sent: dict) -> dict:
                    part = sent["audit"]["outcomes"]
                    return {**sent, "audit": {**sent["audit"], "outcomes": {**part, "records": {**part["records"], **change}}}}
                return state
            await side.refused(asked, "saves_pending", state=held(pending_saves=1))
            await side.refused(asked, "file_mode", state=held(store_mode=False))
            await side.refused(asked, "governance", state=held(released=False))
            await side.refused(asked, "governance", state=held(tombstones=["x"]))
            await side.refused(asked, "governance", state=held(tombstones=None))
            await side.refused(asked, "governance", digests=lambda sent: {**sent, "governance": None})
            await side.refused(asked, "store_closed", state=held(admitted=[PLAN]))
            await side.refused(asked, "bad_frame", state=lambda sent: {
                **sent, "audit": {name: part for name, part in sent["audit"].items() if name != "outcomes"}})
            gone = lambda sent: {**sent, "audit": {**sent["audit"], "outcomes": {**sent["audit"]["outcomes"], "records": None}}}  # noqa: E731
            await side.refused(asked, "store_closed", state=gone)
            few = lambda sent: {**sent, "audit": {**sent["audit"], "outcomes": {**sent["audit"]["outcomes"], "most_rows": 0}}}  # noqa: E731
            await side.refused(asked, "collection_shape", state=few)

            # A collection that is a file, first one that Python reads and then one that it does not.
            loose = side.root / side.path("Records/Loose/_collection.md")
            loose.parent.mkdir(parents=True)
            loose.write_text(events(TWIN, "Loose", storage=FILES))
            await side.refused(asked, "file_mode")
            loose.write_text("---\ntype: collection\ntitle: Loose\n---\n")
            await side.refused(asked, "file_mode")
            loose.unlink()

            rules = policy.governance_root(side.root) / "rules" / "shelf.yaml"
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text("id: x\n")
            served = await asyncio.to_thread(side.ask, asked)
            assert (served.status, served.reason) == ("not_served", "governance")

    asyncio.run(scenario())
    assert side.told["served"] == 1


async def changed_during(side, engine, asked: dict, change) -> object:  # noqa: F811
    """The answer to a call that `change` meets. As in `test_audit_dates_parity`: the engine is stopped in a long listing
    after it let the request in."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    for at in range(20_000):
        (receipts / f"note {at}.txt").touch()
    await side.same(asked)
    for _ in range(20):
        (receipts / "note 0.txt").rename(receipts / "note.txt")
        (receipts / "note.txt").rename(receipts / "note 0.txt")
        frame = await asyncio.to_thread(side.frame, asked["categories"])
        with held_at(receipts, engine[0]) as reached:
            asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", asked, **frame))
            during = await asyncio.to_thread(reached)
            if during:
                change()
        served = await asking
        if during:
            return served
    raise AssertionError("the engine was never met in the listing")


def test_a_rule_that_comes_during_the_call_leaves_the_audit_to_python(side, engine):  # noqa: F811
    async def scenario():
        async with serving():
            await side.create(plan(), {**OPEN, "title": "Awl"})
            await side.create(events(), event("Awl"))

            def rule() -> None:
                rules = policy.governance_root(side.root) / "rules" / "shelf.yaml"
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_text("id: x\n")
            served = await changed_during(side, engine, {"categories": [OUTCOMES]}, rule)
            assert (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_due_state_that_changes_during_the_call_leaves_the_audit_to_python(seen, engine):  # noqa: F811
    async def scenario():
        async with serving():
            await seen.create(claimed())
            await seen.write({"Notes/Failures/Lamp.md": sight("Lamp", 1)})
            await settled(seen)
            served = await changed_during(seen, engine, {"categories": [OBSERVATIONS]}, lambda: seen.due.write_text(json.dumps(projection())))
            assert (served.status, served.reason) == ("not_served", "due_state_behind"), served

    asyncio.run(scenario())
    assert seen.told["served"] == 1


# --- The drawn calls -------------------------------------------------------------------------


def test_the_drawn_calls_come_from_the_seed_alone_and_are_answered(seen):
    kind = KINDS["audit_outcomes"]

    def drawn(seed: int) -> list[dict]:
        return list(kind.draw(random.Random(seed), seen.root, seen.root / "no such store"))

    many = drawn(7)
    assert many == drawn(7) != drawn(8)
    assert len({json.dumps(args) for args in many}) == len(many) >= 1000
    assert {args.get("legacy_sample_limit") for args in many} == {None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)}
    assert {args.get("detail") for args in many} == {None, "actionable", "full"}
    assert {frozenset(args["categories"]) for args in many} == {frozenset(some) for some in (
        [OUTCOMES], [RECURRING], [OBSERVATIONS], [OUTCOMES, RECURRING], [OUTCOMES, OBSERVATIONS], [RECURRING, OBSERVATIONS],
        [OUTCOMES, RECURRING, OBSERVATIONS])}

    async def scenario():
        async with serving():
            await seen.write({"Notes/Zinc.md": diagnosis("Zinc"), "Notes/Failures/Lamp.md": sight("Lamp", 1),
                              "Notes/Failures/Old.md": sight("Lamp old", 2, when=ago(300))})
            await seen.create(plan(), {**OPEN, "title": "Awl"})
            await seen.create(events(), event("Awl"))
            await seen.create(faults(), *(fault(f"{day}", day, seen.path("Notes/Zinc.md")) for day in (1, 2, 3)))
            await seen.create(claimed())
            await settled(seen)
            for args in many[:25]:
                assert await asyncio.to_thread(seen.python, args) == await asyncio.to_thread(seen.python, args)
                reply = await seen.same(args)
                assert reply["summary"]
            # The table words the same call.
            with seen.reading():
                parts = {part: await asyncio.to_thread(getattr(importlib.import_module(module), function), seen.root)
                         for part, (module, function) in kind.state.items()}
            args = {"categories": [OBSERVATIONS, OUTCOMES, RECURRING]}
            served = await asyncio.to_thread(lambda: seen.ask(args, state=lambda state: {**state, **parts}))
            assert served.status == "served", served.reason
            assert json.dumps(served.reply, ensure_ascii=False) == await asyncio.to_thread(seen.python, args)
            assert kind.operation == "audit" and kind.function == "op_audit"

    asyncio.run(scenario())
    assert seen.told == {"served": 25}
