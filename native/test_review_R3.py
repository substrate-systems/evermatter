"""A review of what a recall says of the day: the agenda, Records and dates, compared with Python's own answer.

The generator writes, edits and removes rows between the requests while one engine keeps running, in a vault of either
layout. A longer hunt:

    EVERMATTER_REVIEW_SEEDS=100:20 EVERMATTER_REVIEW_ROUNDS=6 pytest -p conftest native/test_review_R3.py -k generated
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

sys.path[:0] = [folder for folder in (str(Path(__file__).parents[1] / "tests"), str(Path(__file__).parent))
                if folder not in sys.path]

import conftest  # noqa: E402
import test_recall_day_hunt as hunting  # noqa: E402
import test_recall_day_parity as day  # noqa: E402
import test_recall_parity as harness  # noqa: E402
from test_managed_collections_migration import loopback_coordinator  # noqa: E402
from test_read_page_parity import store_vault  # noqa: E402
from test_recall_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
)
from test_search_parity import settled  # noqa: E402

from evermatter import (  # noqa: E402
    activation_conventions,
    init,
    records_rows,
    semantic_contract,
)
from evermatter.query_engine import runtime  # noqa: E402
from evermatter.vault_store import importer  # noqa: E402

# CI runs this folder with `-p conftest`. A run without it takes the suite's fixtures from here.
globals().update({name: held for name, held in vars(conftest).items()
                  if type(held).__name__ == "FixtureFunctionDefinition" and name not in globals()})

pytestmark = [pytest.mark.timeout(int(os.environ.get("EVERMATTER_HUNT_TIMEOUT", "170"))),
              pytest.mark.parametrize("engine", [1 << 30], indirect=True)]

LAYOUTS = {"nested": "Knowledge Base/", "root": ""}


class Review(hunting.Hunt):
    """A `Hunt` in either layout, whose rows change between two requests."""

    def __init__(self, root: Path, socket: Path, packets: list, monkeypatch, layout: str) -> None:  # noqa: F811
        super().__init__(root, socket, packets, monkeypatch)
        self.base = LAYOUTS[layout]

    def ledger(self, text: str, folder: str, rows: list[dict], ident: str) -> bool:
        planning = "semantic_profile: planning" in text
        command, verb, layer = ("plan_memory", "add", "Planning") if planning else ("record_memory", "append", "Records")
        path = f"{self.base}{layer}/{folder}/_collection.md"
        if not self.write(command, action="create", manifest_path=path, manifest_text=text):
            return False
        self.counts["collections"] += 1
        for row in rows:
            self.counts["rows"] += bool(self.write(command, action=verb, collection=ident, item=row))
        return True

    async def opened(self) -> None:
        """The first save through the service, which makes the list of waiting writes that the engine asks for."""
        reply = await day.call(self.client, "create_note", {
            "title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
            "content": "The blocks were measured twice.\n\n## Observations\n- [finding] The wall holds #stone"})
        await settled(self.root, [reply["path"]])

    def rows(self, command: str, ident: str) -> list[dict]:
        return (self.write(command, action="query", collection=ident) or {}).get("rows", [])

    def people(self, name: str) -> str:
        return f"{self.base}Entities/People/{name}.md"

    def follow(self) -> None:
        """What a running service brings up to date after a save."""
        self._manifests()
        semantic_contract.build_corpus_context(self.root)
        self._follow()

    def budgets(self, **budgets: int) -> None:
        path = activation_conventions.override_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema_version": 1, "budgets": budgets}), "utf-8")
        importer.Importer(self.root).import_paths([path.relative_to(self.root).as_posix()])
        activation_conventions.clear_cache()


@pytest.fixture
def layout(request) -> str:
    return getattr(request, "param", "nested")


@pytest.fixture
def review(tmp_path, monkeypatch, layout, engine, packets):  # noqa: F811
    """An empty vault of the layout, as `init` makes it, behind both sides."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(layout))
    with loopback_coordinator(tmp_path) as url, store_vault(tmp_path, monkeypatch, url) as root:
        yield Review(root, engine[1], packets, monkeypatch, layout)


# --- The generator ---------------------------------------------------------------------------

PEOPLE = ("Oona Quillon", "Ivel Brask", "Zoë Va\u0308nt", "Dr. Jarl Orr-Lind", "Лев Морев", "Άννα Σοφός", "Õie Käär",
          "محمد الريحي")
TITLES = ("Tide Log", "Berth Ledger", "Lamp Oil v2.1", "Cafe\u0301 Tab", "Võlgade päevik", "Книга долгов", "Ημερολόγιο Σταθμός",
          "潮位 記録", "سجل الديون", "Rope & Sail 🪢", "Straße Tab", "Tide  Log")
WORDS = ("owes", "lent", "võlgneb", "ديون", "Straße", "borrowed-sums", "loans", "Tide", "cafe\u0301")
#: Words of a script that the engine does not fold. It leaves a turn that holds one to Python, and no ledger that claims one.
FOREIGN = ("долг", "χρέος")
TEXTS = ("calm", "me", "", " ", "long remark " * 30, "one,\r\ntwo", "e\u0301clair ☃", "[[Oona Quillon]] " * 6, "null", "🪢" * 90,
         "x" * 75 + "[[Tide Log|the log]]", "tab\there \u2028 end")
ZONES = (*hunting.ZONES, "America/St_Johns", "Africa/Cairo", "Europe/Dublin")
NOWS = (*hunting.NOWS, "2032-02-29T23:30:00", "2030-04-30T21:59:59", "2030-12-31T12:00:00")
NUMBERS = (0.1, 0.2, -0.3, 0.7, 2.675, 1.005, 3, 4, -5, 0, -0.0, 1e-7, 1e15, 12.35, 1234567.891, 9007199254740993, 1e21)


class World(hunting.World):
    """A random small vault and random requests and changes, the same for the same seed."""

    def __init__(self, seed: int, review: Review) -> None:
        super().__init__(seed)
        self.review = review
        self.words = (*WORDS, *FOREIGN) if self.pick.random() < 0.5 else WORDS
        # In most vaults the engine serves most requests. The others hold what it leaves to Python more often.
        self.plain = self.pick.random() < 0.7
        self.numbers = [number for number in NUMBERS if abs(number) < 1e4] if self.plain else NUMBERS
        self.texts = [text for text in TEXTS if "[[" not in text] if self.plain else TEXTS
        self.names = PEOPLE[:4] + PEOPLE[6:7] if self.plain else PEOPLE
        self.people = [(name, day.key(700 + PEOPLE.index(name))) for name in self.pick.sample(self.names, 3)]
        self.made: dict[str, tuple[dict[str, str], bool, str]] = {}
        self.told: list[str] = []
        self.number = 0

    def moment(self) -> None:
        pick = self.pick
        self.now, self.zone = dt.datetime.fromisoformat(pick.choice(NOWS)).replace(tzinfo=dt.UTC), pick.choice(ZONES)
        if pick.random() < 0.5:
            local = self.now.astimezone(ZoneInfo(self.zone or "UTC"))
            midnight = dt.datetime(local.year, local.month, local.day, tzinfo=local.tzinfo)
            self.now = midnight.astimezone(dt.UTC) + dt.timedelta(seconds=pick.choice((-1, 0, 1)))

    def value(self, kind: str):
        pick = self.pick
        if kind == "links":
            return [super(World, self).value("link") for _ in range(pick.randrange(4))]
        if kind in ("number", "string", "integer", "boolean"):
            return {"number": lambda: pick.choice((*self.numbers, round(pick.uniform(-99, 99), pick.randrange(4)))),
                    "string": lambda: pick.choice(self.texts), "integer": lambda: pick.choice((0, 1, -7, 40, 12) if self.plain else (0, 1, 2**53 + 1, 2**62)),
                    "boolean": lambda: pick.random() < 0.5}[kind]()
        return super().value(kind)

    def row(self, kinds: dict[str, str], planning: bool) -> dict:
        pick, lead = self.pick, "title" if planning else "label"
        row = {name: self.value(kind) for name, kind in kinds.items() if name != lead and name not in CORE
               and pick.random() < (0.9 if name in ("person", "amount", "day") else 0.7)}
        self.number += 1
        row[lead] = pick.choice(("Row", "e\u0301clair", "Käik", "строка", "行", "long " * 40)) + f" {self.number}"
        if planning:
            row |= pick.choice(({"status": "candidate"}, {"status": "waiting"}, {"status": "cancelled"}, {"status": "completed"},
                                {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}))
        return row

    def text(self, at: int, title: str) -> tuple[str, dict[str, str], bool, str]:
        pick, planning, ident = self.pick, at % 3 == 2, day.key(500 + at)
        kinds = {"title" if planning else "label": "string"}
        if planning:
            kinds |= dict.fromkeys(CORE, "string")
        kinds |= {name: kind for name, kind in (
            ("day", "date"), ("seen", "datetime"), ("later", "date"), ("who", "string"), ("phase", "enum"), ("changed", "date"),
            ("person", pick.choice(("link", "link", "links"))), ("amount", pick.choice(("number", "number", "integer"))), ("wet", "boolean"), ("märge", "string"))
            if pick.random() < (0.92 if name in ("day", "person", "amount") else 0.6)}
        if pick.random() < 0.3:
            kinds |= {f"extra_{number}": pick.choice(("string", "boolean", "number")) for number in range(9)}
        dates = [name for name in ("day", "seen", "later", "changed") if name in kinds]
        declared = ""
        if dates and pick.random() < 0.8:
            roles = {pick.choice(("starts", "ends", "due")): pick.choice(dates), "due": pick.choice(dates)}
            if "phase" in kinds and pick.random() < 0.6:
                roles |= {"state": "phase", "closed_states": "[cancelled]"}
            if "who" in kinds and pick.random() < 0.3:
                roles["label"] = "who"
            declared += "dated: {" + ", ".join(f"{role}: {name}" for role, name in roles.items()) + "}\n"
        if planning and "who" in kinds and dates and pick.random() < 0.7:
            note = ", deferral_note: märge" if "märge" in kinds else ""
            declared += f"follow_up: {{owner: who, vault_owner: ['me'], deferred_until: {pick.choice(dates)}{note}}}\n"
        elif not planning and "who" in kinds and pick.random() < 0.2:
            declared += "follow_up: {owner: who}\n"
        if not planning and {"person", "amount"} <= kinds.keys():
            order = f", order: {pick.choice(dates)}" if dates and pick.random() < 0.8 else ""
            state = f", state: {pick.choice([name for name in ('phase', 'wet', 'who') if name in kinds])}" \
                if {"phase", "wet", "who"} & kinds.keys() and pick.random() < 0.7 else ""
            show = pick.sample([name for name in kinds if name not in ("person", "label")], 2) if len(kinds) > 4 else []
            recent = pick.choice(("", ", recent: 0", ", recent: 1", ", recent: 10"))
            declared += f"subject: {{field: person, measure: amount{order}{state}, show: [{', '.join(show)}]{recent}}}\n"
            declared += f"claims:\n  terms: {json.dumps(pick.sample(self.words, 3), ensure_ascii=False)}\n"
        keyed = [name for name in (*dates, "amount", "who", "phase") if name in kinds]
        if keyed and pick.random() < 0.6:
            declared += "indexes:\n" + "".join(
                f"  by_{number}: {{keys: [" + ", ".join(
                    f"{{field: {name}, direction: {pick.choice(('asc', 'desc'))}}}"
                    for name in pick.sample(keyed, min(len(keyed), pick.choice((1, 1, 2, 3))))) + "]}\n"
                for number in range(pick.choice((1, 2))))
        declared += pick.choice(("", "view_mode: summary\n"))
        specs = {"enum": "{type: enum, enum: [booked, cancelled]}", "string": "{type: string}",
                 "links": "{type: array, items: {type: link}}"}
        fields = {name: specs.get(kind, f"{{type: {kind}}}") for name, kind in kinds.items()}
        if "amount" in kinds and pick.random() < 0.5:
            fields["amount"] = f"{{type: {kinds['amount']}, unit: {pick.choice(('metre', 'kilogram'))}, description: \"Võlg: {'a word ' * pick.choice((1, 40))}\"}}"
        fields[next(iter(fields))] = "{type: string, required: true}"
        return hunting.ledger(ident, json.dumps(title, ensure_ascii=False), declared, fields), kinds, planning, ident

    def build(self) -> dict[str, str]:
        """Write the collections with their rows, and give the pages."""
        pick, review = self.pick, self.review
        titles = pick.sample([title for title in TITLES if not self.plain or "潮" not in title], 3)
        for at, title in enumerate(titles):
            text, kinds, planning, ident = self.text(at, title)
            rows = [self.row(kinds, planning) for _ in range(pick.choice((0, 1, 4, 8, 12)))]
            if review.ledger(text, pick.choice((title, f"Folder {at}")).replace(":", ""), rows, ident):
                self.made[ident] = (kinds, planning, text)
                self.titles.append(title)
            else:
                review.counts["manifest refused"] += 1
        pages = {}
        for name, ident in self.people:
            alias = f"aliases: [{json.dumps(name.split()[-1], ensure_ascii=False)}]\n" if pick.random() < 0.7 else ""
            due = pick.choice(("2024-03-01", "2025-06-01", "2024-02-29"))
            pages[review.people(name)] = hunting.person(name, ident, alias) if pick.random() < 0.7 else day._promised(
                name, due, ident=ident, kind="entity", links=tuple(self.titles[:1]))
        links = [*self.titles, "Folder 0", "Folder 1/_collection", *(title.upper() for title in self.titles)]
        chosen = " and ".join(f"[[{link}]]" for link in pick.sample(links, 3))
        pages[f"{review.base}{'Notes/' if review.base else ''}Insights/Mooring Plan.md"] = (
            f"---\ntype: insight\nevermatter_id: {day.key(880)}\nstatus: active\n---\n\n# Mooring Plan\n\nSee {chosen}.\n")
        if pick.random() < 0.5:
            pages[f"{review.base}{'Notes/' if review.base else ''}Insights/Pier Rope.md"] = day._promised(
                "Pier Rope", "2024-04-01", ident=day.key(881), links=tuple(name for name, _ in self.people[:2]))
        self.titles = self.titles or ["Nothing kept"]
        return pages

    def change(self) -> str:
        """Save, replace or remove something, as a person does between two questions."""
        pick, review = self.pick, self.review
        if not self.made:
            return "nothing"
        ident = pick.choice([*self.made])
        kinds, planning, text = self.made[ident]
        command, verb = ("plan_memory", "add") if planning else ("record_memory", "append")
        held = review.rows(command, ident)
        what = pick.choice(("add", "update", "update", "update", "retract", "retract", "retitle", "redate", "rename", "budget"))
        if what == "budget":
            review.budgets(records_rows=pick.choice((1, 3, 5, 10)), records_scan_rows=pick.choice((0, 5, 500)),
                           records_max_collections=pick.choice((1, 2, 4)))
            return what
        if what == "rename":
            name, ident = pick.choice(self.people)
            alias = f"aliases: [{json.dumps(name.split()[0], ensure_ascii=False)}]\n" if pick.random() < 0.5 else ""
            page = hunting.person(name, ident, alias, pick.choice(("active", "superseded", "archived")))
            harness.seed(review.root, {review.people(name): page.replace(f"# {name}", f"# {pick.choice((name, name + ' Junior'))}")})
            return what
        if what in ("retitle", "redate"):
            title, dates = pick.choice(TITLES), [name for name, kind in kinds.items() if kind in ("date", "datetime")]
            fresh = {"retitle": ("title: ", f"title: {json.dumps(title, ensure_ascii=False)}"),
                     "redate": ("dated: ", f"dated: {{due: {pick.choice(dates or ['day'])}}}")}[what]
            changed = "\n".join(fresh[1] if line.startswith(fresh[0]) else line for line in text.split("\n"))
            guards = (review.write(command, action="inspect", collection=ident) or {}).get("lifecycle_guards")
            if guards and review.write(command, action="revise", collection=ident, manifest_text=changed, **guards):
                self.made[ident] = (kinds, planning, changed)
                self.titles.append(title if what == "retitle" else self.titles[-1])
                review.counts[what] += 1
            return what
        if what == "add" or not held:
            review.counts["add"] += bool(review.write(command, action=verb, collection=ident, item=self.row(kinds, planning)))
            return "add"
        row = pick.choice(held)
        if what == "retract" and not planning:
            review.counts["retract"] += bool(review.write(command, action="retract", collection=ident, item_id=row["id"]))
            return what
        fresh = self.row(kinds, planning)
        changes = {name: fresh[name] for name in fresh if name not in ("title", "label", *CORE) and pick.random() < 0.6}
        gone = [name for name in kinds if row.get(name) is not None and name not in changes and name not in ("title", "label", *CORE)]
        extra = {"delete_fields": gone[:1]} if gone and not planning and pick.random() < 0.5 else {}
        review.counts["update"] += bool((changes or extra) and review.write(
            command, action="update", collection=ident, item_id=row["id"], changes=changes, **extra))
        return "update"

    def ask(self) -> dict:
        pick = self.pick
        (one, _), (two, _), log = pick.choice(self.people), pick.choice(self.people), pick.choice(self.titles)
        word = pick.choice(self.words)
        turn = pick.choice((f"{one} {word}", f"{one} {word} {two}", f"What does {one} say of {word}?", log, f"What does the {log} say?",
                            f"{log} {one} {word}", "What is due today?", " and ".join(self.titles[-3:]), "Mooring Plan", "What did the Mooring Plan say?", f"{one} {two} owes loans"))
        return {"turn": turn, "max_chars": pick.choice((pick.randrange(900, 7000), pick.randrange(900, 7000), 12000, 40000))}


# nosemgrep: ep-word-set -- the fields that the Planning profile itself fixes
CORE = ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "parent", "area")


def seeds() -> list[int]:
    first, _, count = os.environ.get("EVERMATTER_REVIEW_SEEDS", "3:1").partition(":")
    return list(range(int(first), int(first) + int(count or 1)))


@pytest.mark.parametrize("layout", [*LAYOUTS], indirect=True)
@pytest.mark.parametrize("seed", seeds())
def test_a_generated_vault_that_changes_reads_the_same_on_both_sides(review, seed, layout):
    """Rows are saved, replaced and removed between the requests. Catches an answer that the engine held from before a
    change, on another day or under another title, and a wrong sum, order, count or date."""
    world, wrong, blocks = World(seed, review), [], 0
    review.counts["due"] = 0

    async def scenario() -> None:
        nonlocal blocks
        asked: list[dict] = []
        await review.opened()
        await review.settle(await asyncio.to_thread(world.build))
        for number in range(int(os.environ.get("EVERMATTER_REVIEW_ROUNDS", "2"))):
            done = [await asyncio.to_thread(world.change) for _ in range(world.pick.randrange(1, 4))] if number else []
            if done:
                await asyncio.to_thread(review.follow)
            # After a change most rounds ask the same again on the same day, where an answer that was held would show.
            again, asked = asked if world.pick.random() < 0.75 else [], []
            for at in range(8):
                if at == 3 and again:
                    world.zone = world.pick.choice(ZONES)
                elif at % 3 == 0 and not (again and at < 3):
                    world.moment()
                review.now, review.zone = world.now, world.zone
                args = again[at] if at < min(5, len(again)) else world.ask()
                asked.append(args)
                python, ours = await review.ask(args)
                if ours is None:
                    continue
                review.counts["due"] += "relevant_due_refs" in python
                blocks += bool(python.keys() & {"agenda", "records", "subject_records"})
                if found := harness.difference(python, ours):
                    wrong.append((number, done, args, str(review.now), review.zone, found))

    review.run(scenario)
    print(f"review {layout} seed {seed}: compared {blocks} {dict(review.counts)}")
    if keep := os.environ.get("EVERMATTER_REVIEW_KEEP"):
        with Path(keep).open("a", encoding="utf-8") as out:
            out.write(json.dumps({"seed": seed, "layout": layout, "blocks": blocks, "counts": dict(review.counts),
                                  "wrong": wrong, "manifests": [text for *_, text in world.made.values()]}, ensure_ascii=False) + "\n")
    assert not wrong, "\n".join(map(str, wrong))[:6000]
    # In a longer hunt a vault can hold one value that leaves each of its recalls to Python.
    if "EVERMATTER_REVIEW_SEEDS" not in os.environ:
        assert blocks, ("the generator compared nothing", review.counts)


# --- One change of the code each, which no other test noticed --------------------------------

DUE = "dated: {due: day}\n"
MARA = "evermatter://memory/" + day.MARA
OWED = "claims:\n  terms: [owes]\nsubject: {field: person, measure: amount, order: day}\n"
NEWEST_FIRST = "indexes:\n  by_day: {keys: [{field: day, direction: desc}]}\n"


def told(review: Review, steps, ledgers: dict[str, tuple[str, list[dict]]], pages: dict[str, str] | None = None) -> list[dict]:
    """Python's replies in the order of the steps, each equal to the engine's. A step is a request, or a change to make
    before the next one."""
    replies = []

    async def scenario() -> None:
        await review.opened()
        for at, (folder, (text, rows)) in enumerate(ledgers.items()):
            assert await asyncio.to_thread(review.ledger, text, folder, rows, day.key(500 + at)), folder
        assert review.counts["rows"] == sum(len(rows) for _, rows in ledgers.values()), review.counts
        await review.settle({review.people("Mara Quillon"): hunting.person("Mara Quillon", day.MARA), **(pages or {})})
        for step in steps:
            if callable(step):
                await asyncio.to_thread(step)
                await asyncio.to_thread(review.follow)
                continue
            python, ours = await review.ask({"turn": step} if isinstance(step, str) else step)
            assert ours is not None, (step, review.counts)
            assert not (found := harness.difference(python, ours)), (step, found)
            replies.append(python)

    review.run(scenario)
    return replies


def tide(ident: str, title: str = "Tide Log", declared: str = "", fields: dict[str, str] = hunting.FIELDS) -> str:
    return hunting.ledger(ident, title, declared, fields)


def test_the_agenda_follows_a_save_on_the_same_day_and_another_zone(review):
    """A visit is added, moved and withdrawn, and the person asks the same again. An agenda that was held from before
    the save still names the old visits. Then the person travels, and a late visit falls on another day of the same date."""
    log, late = day.key(500), "2030-02-14T19:00:00Z"
    fields = {**hunting.FIELDS, "day": "{type: datetime}"}
    turn = "What is due today?"

    def add() -> None:
        assert review.write("record_memory", action="append", collection=log, item={"label": "Visit two", "day": "2030-02-14T09:00:00Z"})

    def move() -> None:
        [row] = [row for row in review.rows("record_memory", log) if row["label"] == "Visit two"]
        assert review.write("record_memory", action="update", collection=log, item_id=row["id"], changes={"day": "2030-02-16T09:00:00Z"})

    def withdraw() -> None:
        [row] = [row for row in review.rows("record_memory", log) if row["label"] == "Visit two"]
        assert review.write("record_memory", action="retract", collection=log, item_id=row["id"])

    def travel() -> None:
        review.zone = "Europe/Berlin"

    replies = told(review, [turn, add, turn, move, turn, withdraw, turn, travel, turn],
                   {"Tide Log": (tide(log, declared=DUE, fields=fields), [{"label": "Visit late", "day": late}])})
    assert [(reply["agenda"]["counts"]["today"], reply["agenda"]["counts"]["next_days"]) for reply in replies] \
        == [(0, 1), (1, 1), (0, 2), (0, 1), (1, 0)]


@pytest.mark.parametrize("now, today", [("2030-03-10T12:00:00", 2), ("2030-11-03T12:00:00", 2)], ids=["skipped", "repeated"])
def test_a_day_whose_midnight_the_clocks_skip_or_repeat_begins_where_python_begins_it(review, now, today):
    """In Havana the clocks go from 0:00 to 1:00 in spring, and in autumn from 1:00 back to 0:00. A visit in the hour
    before such a midnight belongs to the day before, and one in the repeated hour to the day itself."""
    review.now, review.zone = dt.datetime.fromisoformat(now).replace(tzinfo=dt.UTC), "America/Havana"
    first = {"2030-03-10T12:00:00": "2030-03-10T05:00:00", "2030-11-03T12:00:00": "2030-11-03T04:00:00"}[now]
    start = dt.datetime.fromisoformat(first)
    rows = [{"label": f"Visit {name}", "day": f"{(start + dt.timedelta(minutes=minutes)).isoformat()}Z"}
            for name, minutes in (("before", -30), ("first", 0), ("after", 30))]
    fields = {**hunting.FIELDS, "day": "{type: datetime}"}
    [reply] = told(review, ["What is due today?"], {"Tide Log": (tide(day.key(500), declared=DUE, fields=fields), rows)})
    assert reply["agenda"]["counts"]["today"] == today


def test_a_page_of_rows_says_what_it_leaves_out(review, monkeypatch):
    """A ledger has more fields than a reply shows, and more rows than Python counts. A reply that gives the bound for a
    total, or that is silent on the fields, reads as the whole ledger."""
    monkeypatch.setattr(records_rows, "COUNT_CAP", 6)
    fields = {**hunting.FIELDS, **{f"extra_{at}": "{type: string}" for at in range(12)}}
    rows = [{"label": f"Visit {at}", "day": f"2030-02-{at + 1:02}", "extra_3": "calm"} for at in (3, 8, 1, 5, 2, 7, 4, 6)]
    [reply] = told(review, [{"turn": "Tide Log", "max_chars": 16_000}],
                   {"Tide Log": (tide(day.key(500), declared=NEWEST_FIRST, fields=fields), rows)})
    [entry] = reply["records"]["entries"]
    assert (entry["total"], entry["more_than"], entry["state"]) == (None, 6, "partial")
    assert entry["left_out"]["fields"] > 0


def test_a_ledger_whose_sums_stand_above_is_no_rest_to_read(review):
    """The person names the ledger and the one who owes. The sums stand above, so the ledger's line in the rows is no
    gap, and the reply offers no call that reads it once more."""
    rows = [{"label": f"Loan {at}", "person": MARA, "amount": at, "day": f"2030-02-0{at}"} for at in (3, 1, 2)]
    [reply] = told(review, [{"turn": "What does the Tide Log say that Mara Quillon owes me?", "max_chars": 16_000}],
                   {"Tide Log": (tide(day.key(500), declared=OWED), rows)})
    assert reply["subject_records"]["entries"] and reply["records"]["entries"]


def test_the_rows_that_the_sums_read_count_against_the_reads_of_the_recall(review, monkeypatch):
    """Python spends one allowance on the sums and on the ledgers below them. Where the sums took the last of it, Python
    shows fewer rows. An engine that starts afresh shows rows that Python does not."""
    profile = runtime.PROFILES["records"]
    monkeypatch.setitem(runtime.PROFILES, "records", {**profile, "max_row_visits": 14})
    owed = [{"label": f"Loan {at}", "person": MARA, "amount": at, "day": f"2030-02-{at:02}"} for at in (3, 9, 1, 7, 10, 2, 8, 5, 4, 6)]
    visits = [{"label": f"Visit {at}", "day": f"2030-02-0{at}"} for at in (4, 1, 6, 2, 8, 3, 7, 5)]
    ledgers = {"Lamp Tab": (tide(day.key(500), "Lamp Tab", OWED.replace("order: day", "order: day, recent: 10")), owed),
               "Tide Log": (tide(day.key(501), declared=NEWEST_FIRST), visits)}
    found = []

    async def scenario() -> None:
        await review.opened()
        for folder, (text, rows) in ledgers.items():
            assert await asyncio.to_thread(review.ledger, text, folder, rows, text.split("exomem_id: ")[1][:36])
        await review.settle({review.people("Mara Quillon"): hunting.person("Mara Quillon", day.MARA)})
        for turn in ("Tide Log", "What of the Tide Log and what Mara Quillon owes me?"):
            found.append(await review.ask({"turn": turn, "max_chars": 16_000}))

    review.run(scenario)
    (_, alone), (python, both) = found
    assert alone is not None, review.counts
    assert python["subject_records"]["entries"]
    assert both is None or not (wrong := harness.difference(python, both)), wrong


@pytest.mark.parametrize("layout", ["root"], indirect=True)
def test_a_link_by_a_whole_path_reaches_the_ledger_at_that_path_and_follows_its_new_name(review):
    """A page links a ledger by its whole path, and an older ledger lies in a folder that repeats the path. The link names
    one ledger. Another link says a title that a ledger gets later: from then on the page leads there."""
    page = ("---\ntype: insight\nstatus: active\n---\n\n# Mooring Plan\n\n"
            "See [[Records/Tide Log/_collection]] and [[Winter Stock]].\n")
    rope = tide(day.key(502), "Rope Stock")

    def rename() -> None:
        guards = review.write("record_memory", action="inspect", collection=day.key(502))["lifecycle_guards"]
        assert review.write("record_memory", action="revise", collection=day.key(502),
                            manifest_text=rope.replace("title: Rope Stock", "title: Winter Stock"), **guards)

    turn = "What did the Mooring Plan say?"
    replies = told(review, [turn, rename, turn], {
        "Tide Log": (tide(day.key(500), "Tide Log"), [{"label": "Visit new"}]),
        "Attic/Records/Tide Log": (tide(day.key(501), "Attic Log"), [{"label": "Visit old"}]),
        "Rope Stock": (rope, [{"label": "Rope one"}])}, {"Insights/Mooring Plan.md": page})
    linked = [[entry["collection"]["title"] for entry in reply["records"]["entries"] if entry["reached_by"] == "linked"]
              for reply in replies]
    # Such a line names the ledger by its folder.
    assert linked == [["Tide Log"], ["Tide Log", "Rope Stock"]]
