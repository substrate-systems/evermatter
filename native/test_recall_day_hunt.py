"""Compare what a recall says of dates, the agenda and records with Python's, over generated vaults.

The first tests hold single differences that a long hunt found. The last one holds the generator. A longer hunt:

    EVERMATTER_HUNT_SEEDS=100:40 EVERMATTER_HUNT_ROUNDS=3 pytest -p conftest native/test_recall_day_hunt.py -k generated
"""

from __future__ import annotations

import asyncio
import collections
import datetime as dt
import json
import os
import random
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

sys.path[:0] = [folder for folder in (str(Path(__file__).parents[1] / "tests"), str(Path(__file__).parent))
                if folder not in sys.path]

import conftest  # noqa: E402
import test_recall_day_parity as day  # noqa: E402
import test_recall_parity as harness  # noqa: E402
from _public_call import public_call  # noqa: E402
from test_recall_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    vault_root,  # noqa: F401
)
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    agenda,
    commands,
    due_state,
    episode_nudge,
    read_engine_client,
    readiness,
    record_currency,
    records_digest,
    semantic_contract,
    time_zone_setting,
    writer_lease,
)
from evermatter.collection_store import capability, connection  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402

# CI runs this folder with `-p conftest`. A run without it takes the suite's fixtures from here.
globals().update({name: held for name, held in vars(conftest).items()
                  if type(held).__name__ == "FixtureFunctionDefinition" and name not in globals()})

pytestmark = [pytest.mark.timeout(int(os.environ.get("EVERMATTER_HUNT_TIMEOUT", "170"))),
              pytest.mark.parametrize("engine", [1 << 30], indirect=True)]

NOON = dt.datetime(2030, 2, 14, 10, tzinfo=dt.UTC)
FIELDS = {"label": "{type: string, required: true}", "person": "{type: link}", "amount": "{type: number}",
          "day": "{type: date}"}
COMMANDS = {command.name: command for command in commands.PRODUCT_COMMANDS}


def ledger(ident: str, title: str, declared: str = "", fields: dict[str, str] = FIELDS, inline: bool = False) -> str:
    planning = "title" in fields
    key = "title" if planning else "label"
    schema = (f"item_schema: {{natural_key: [{key}], fields: {{{', '.join(f'{name}: {spec}' for name, spec in fields.items())}}}}}\n"
              if inline else f"item_schema:\n  natural_key: [{key}]\n  fields:\n"
              + "".join(f"    {name}: {spec}\n" for name, spec in fields.items()))
    return (f"---\ntype: collection\nexomem_id: {ident}\ntitle: {title}\n"
            f"semantic_profile: {'planning' if planning else 'records'}\ncollection_version: 1\nschema_version: 1\n"
            f"lifecycle: active\n{declared}storage:\n  strategy: sqlite\n  source: Items\n  format_version: 1\n"
            f"{schema}---\n\nAn invented collection.\n")


def person(name: str, ident: str, more: str = "", status: str = "active") -> str:
    return (f"---\ntype: entity\nentity_type: person\nevermatter_id: {ident}\nstatus: {status}\n{more}---\n\n# {name}\n\n"
            "## Summary\n\nA friend.\n")


class Hunt:
    """One vault behind a served Python and an engine, on a day that the test sets."""

    def __init__(self, root: Path, socket: Path, packets: list, monkeypatch) -> None:  # noqa: F811
        self.root, self.packets, self.now, self.zone = root, packets, NOON, "Asia/Kathmandu"
        self.engine = read_engine_client.ReadEngineClient(socket)
        self.engine.reopen_store(1)
        self.counts: collections.Counter = collections.Counter()
        hunt = self

        class Now(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return hunt.now.astimezone(tz) if tz else hunt.now.replace(tzinfo=None)

        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        day._indexes_follow(monkeypatch)
        monkeypatch.setattr(records_digest, "dt", SimpleNamespace(datetime=Now, UTC=dt.UTC))
        monkeypatch.setattr(record_currency, "_now", lambda: hunt.now)
        monkeypatch.setattr(agenda, "_now", lambda: hunt.now)
        monkeypatch.setattr(time_zone_setting, "current", lambda _root: SimpleNamespace(
            name=hunt.zone, why=None if hunt.zone else "no time zone is set"))

    def write(self, command: str, **args) -> dict | None:
        """The reply of a public command, or none where the store refuses it."""
        why = {} if args["action"] in ("query", "inspect") else {"why": "An invented day"}
        try:
            with request_scope(owner_principal(surface="mcp")), library_scope():
                for _ in range(20):
                    reply = writer_lease.invoke_command(COMMANDS[command], self.root, **why, **args)
                    wait = ((reply.get("error") or {}).get("retry") or {}).get("after_s")
                    if wait is None:
                        return None if reply.get("error") else reply
                    time.sleep(min(wait, 1))
        except Exception:  # noqa: BLE001 -- a generated value that the store refuses is no row
            self.counts["write refused"] += 1
        return None

    def ledger(self, text: str, folder: str, rows: list[dict], ident: str) -> None:
        planning = "semantic_profile: planning" in text
        command, verb, layer = (("plan_memory", "add", "Planning") if planning else ("record_memory", "append", "Records"))
        path = f"Knowledge Base/{layer}/{folder}/_collection.md"
        if self.write(command, action="create", manifest_path=path, manifest_text=text):
            self.counts["collections"] += 1
            for row in rows:
                self.counts["rows"] += bool(self.write(command, action=verb, collection=ident, item=row))

    def _follow(self) -> None:
        harness.indexed(self.root)
        harness.warmed(self.root)
        semantic_contract.build_corpus_context(self.root)
        due_state.reconcile(self.root)

    def _manifests(self) -> None:
        """A service's watcher gives a manifest its rows after the store wrote the file."""
        harness.published(self.root)
        with closing(sqlite3.connect(f"file:{connection.store_path(self.root)}?mode=ro", uri=True)) as conn:
            paths = [path for path, in conn.execute("SELECT manifest_path FROM collections")]
        importer.Importer(self.root).import_paths(paths)
        day._known(self.root)

    async def settle(self, pages: dict[str, str]) -> None:
        saved = await asyncio.to_thread(harness.seed, self.root, pages) if pages else []
        await settled(self.root, saved, files=False)
        await asyncio.to_thread(self._manifests)
        await settled(self.root, saved, files=False)
        await asyncio.to_thread(self._follow)
        for _ in range(100):
            if (await self.python({"turn": "warm up"})).get("map", {}).get("stale") is False:
                return
            await asyncio.sleep(0.2)
        raise AssertionError("the map stays stale")

    async def python(self, args: dict) -> dict:
        for _ in range(10):
            self.packets.clear()
            await asyncio.to_thread(harness.warmed, self.root)
            episode_nudge.reset_state()
            reply = await self.client.call_tool(*public_call("recall_context", args), raise_on_error=False)
            assert not reply.is_error, reply
            [kept] = self.packets
            if "request_budget" not in kept["packet"]:
                return kept["packet"]
            await asyncio.sleep(0.2)
        raise AssertionError("Python ran out of time")

    async def ask(self, args: dict) -> tuple[dict, dict | None]:
        """Python's packet and the engine's. None in the place of the engine's where it refuses."""
        for _ in range(8):
            packet = await self.python(args)
            for _ in range(200):
                served = await asyncio.to_thread(harness.engine_recall, self.engine, self.root, args)
                if served.reason != "warming":
                    break
                await asyncio.sleep(0.05)
            if harness.behind(served) or served.reason == "due_state_behind":
                await asyncio.sleep(0.3)
                await asyncio.to_thread(self._follow)
            elif served.reason == "due_rows_late":  # the door's answer about the days came after its time limit
                await asyncio.sleep(0.2)
            elif served.status == "served" and harness.unread(packet) - harness.unread(served.reply):
                await asyncio.sleep(0.3)
            else:
                break
        self.counts["served" if served.status == "served" else f"refused:{served.reason}"] += 1
        return packet, harness.at_one_time(packet, served.reply) if served.status == "served" else None

    def run(self, scenario) -> None:
        async def whole() -> None:
            async with serving() as self.client:
                await scenario()

        readiness.reset()
        try:
            with request_scope(owner_principal(surface="mcp")):
                asyncio.run(whole())
        finally:
            readiness.reset()

    def answers(
        self, declared: str, rows: list[dict], args: dict, fields: dict[str, str] = FIELDS, inline: bool = False,
    ) -> tuple[dict, dict | None]:
        """Both sides on a vault of one person and the ledger "Tide Log"."""
        found = []

        async def scenario() -> None:
            text = ledger(day.TIDES, "Tide Log", declared, fields, inline)
            await asyncio.to_thread(self.ledger, text, "Tide Log", rows, day.TIDES)
            assert (self.counts["collections"], self.counts["rows"]) == (1, len(rows))
            await self.settle({f"{day.PEOPLE}/Mara Quillon.md": person("Mara Quillon", day.MARA)})
            found.extend(await self.ask(args))

        self.run(scenario)
        return found[0], found[1]


@pytest.fixture
def hunt(vault_root, engine, packets, monkeypatch):  # noqa: F811
    return Hunt(vault_root, engine[1], packets, monkeypatch)


@pytest.mark.parametrize("line_end", ["\u2028", "\x85"], ids=["line-separator", "next-line"])
def test_an_agenda_declared_after_an_unusual_line_end_is_left_to_python(hunt, line_end):
    """The note above `dated` in a ledger's header ends with a line separator, as text pasted from a web page can. Python
    lists the visits that are due. An engine that takes the declaration for a part of the note says that nothing is."""
    rows = [{"label": "Visit one", "day": "2030-02-14"}, {"label": "Visit two", "day": "2030-02-16"}]
    python, ours = hunt.answers(f"# When a visit is due.{line_end}dated: {{due: day}}\n", rows,
                                {"turn": "What is due today?"})
    assert (python["agenda"]["counts"]["today"], python["agenda"]["counts"]["next_days"]) == (1, 1)
    assert ours is None and hunt.counts["refused:collection_shape"] == 1, (hunt.counts, ours)


CHILD_TABLE = "  tables:\n    - field: calls\n      columns: [{field: ship, type: link, link_kind: wikilink}]\n"


@pytest.mark.parametrize("recipe", [
    "", f"kept: &kept\n  version: 1\n{CHILD_TABLE}record_presentation: *kept\n",
    'record_presentation:\n  version: 1\n  summary:\n    - {field: label, label: "Called\nand: seen"}\n' + CHILD_TABLE,
], ids=["none", "alias", "below-a-quoted-text"])
def test_a_table_of_child_rows_is_left_to_python_wherever_its_header_declares_it(hunt, recipe):
    """A table declares that a text in a child row is a link, which Python may have to withhold. An engine that misses
    the table reads the collection by rules that it does not have."""
    calls = {"calls": "{type: array, items: {type: object, properties: {ship: {type: string}}}}"}
    rows = [{"label": "Visit one", "day": "2030-02-14", "calls": [{"ship": "[[Mara Quillon]]"}]}]
    python, ours = hunt.answers(recipe, rows, {"turn": "Tide Log"}, FIELDS | calls)
    assert "Visit one" in json.dumps(python["records"])
    if recipe:
        assert ours is None and hunt.counts["refused:collection_shape"] == 1, (hunt.counts, ours)
    else:
        assert ours is not None, hunt.counts
        assert not (found := harness.difference(python, ours)), found


@pytest.mark.parametrize("inline", [False, True], ids=["block", "inline"])
@pytest.mark.parametrize("role, name, spec, value", [
    ("measure", "cost.eur", "{type: number}", 7), ("order", "seen.at", "{type: date}", "2030-02-11"),
    ("state", "phase.now", "{type: string}", "open"), ("show", "part.name", "{type: string}", "hinge"),
])
def test_a_sum_over_a_field_below_an_undeclared_one_is_left_to_python(hunt, role, name, spec, value, inline):
    """Python reads `cost.eur` as a part of the field `cost`. Where nothing declares that one, no reader may see it, and
    Python says that a field of the sum cannot be read. An engine that looks for the literal name shows a total."""
    roles = {"field": "person", "measure": "amount", "recent": 2, role: [name] if role == "show" else name}
    declared = f"claims: {{terms: [owes]}}\nsubject: {json.dumps(roles)}\n"
    rows = [{"label": "Visit one", "person": f"evermatter://memory/{day.MARA}", "amount": 2, "day": "2030-02-10", name: value}]
    python, ours = hunt.answers(declared, rows, {"turn": "What does Mara Quillon owe me?"}, FIELDS | {name: spec}, inline)
    [entry] = python["subject_records"]["entries"]
    assert role == "show" or entry["state"] == "unavailable", entry
    assert name not in json.dumps(entry.get("newest", [])), entry
    assert ours is None and hunt.counts["refused:collection_shape"] == 1, (hunt.counts, ours)


@pytest.mark.parametrize("name, spec, value", [
    ("item_key", "{type: string}", "locker 4"), ("odd", "{type: enum, enum: [a, 1]}", "a"),
], ids=["the-key", "a-mixed-enum"])
def test_rows_that_a_query_does_not_show_as_written_are_left_to_python(hunt, name, spec, value):
    """Python shows a row's own identity as its `item_key`, and says that a ledger with a mixed enum cannot be read."""
    rows = [{"label": "Visit one", "day": "2030-02-14", name: value}]
    _python, ours = hunt.answers("", rows, {"turn": "Tide Log"}, FIELDS | {name: spec})
    assert ours is None and hunt.counts["refused:collection_shape"] == 1, (hunt.counts, ours)


WRITTEN = {"passed": "2030-W07-1", "packed": "20300212", "today": "2030-W07-4", "soon": "20300216"}
DATED = ("dated: {due: day}\nsubject: {field: person, measure: amount, order: day, show: [day], recent: 3}\n"
         "claims:\n  terms: [owes]\n")


@pytest.mark.parametrize("turn, declared", [
    ("Tide Log", "view_mode: summary\n"), ("Tide Log", DATED), ("What is due today?", DATED),
    ("What does Mara Quillon owe me?", DATED)], ids=["ledger", "dated-ledger", "agenda", "sum"])
def test_a_date_in_another_form_is_named_and_placed_as_python_does(hunt, turn, declared):
    """The store takes "2030-W07-1" and "20300212" for dates and keeps them as written. A reply that repeats the week
    tells no person which day passed, and an order by the written text puts the days in another place."""
    rows = [{"label": f"Visit {name}", "day": written, "person": f"evermatter://memory/{day.MARA}", "amount": 2}
            for name, written in WRITTEN.items()]
    python, ours = hunt.answers(declared, rows, {"turn": turn})
    if "summary" in declared:
        assert "day 2030-02-11 has passed" in json.dumps(python["records"])
    assert ours is not None, hunt.counts
    assert not (found := harness.difference(python, ours)), found


@pytest.mark.parametrize("turn", ["What does Mara Quillon owe me?", "What is due today?", "Tide Log"],
                         ids=["sum", "agenda", "ledger"])
def test_a_ledger_that_claims_a_turn_in_several_languages_is_read(hunt, turn):
    """A ledger's claims say the same in four languages. An engine that cannot fold one of these words, which none of its
    turns holds, leaves every recall of the vault to Python."""
    rows = [{"label": "Visit one", "day": "2030-02-14", "person": f"evermatter://memory/{day.MARA}", "amount": 2}]
    python, ours = hunt.answers(DATED.replace("[owes]", "[долг, owes, χρέος, պարտք]"), rows, {"turn": turn})
    assert ours is not None, hunt.counts
    assert not (found := harness.difference(python, ours)), found


@pytest.mark.parametrize("written", ["20300201T00:00:00Z", "2030-W05-5T0930+02"], ids=["packed", "week"])
def test_a_plan_that_is_put_off_until_a_moment_in_another_form_is_served(hunt, written):
    """The store takes these spellings of a moment and keeps them as written. One plan of this kind in the agenda leaves
    every recall of the vault to Python, where the engine reads only the usual spelling."""
    core = ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "parent", "area", "who", "reason")
    fields = {"title": "{type: string, required: true}", **dict.fromkeys(core, "{type: string}"), "later": "{type: datetime}"}
    declared = "view_mode: summary\nfollow_up: {owner: who, vault_owner: [me], deferred_until: later, deferral_note: reason}\n"
    plan = {"title": "Mend the lamp", "kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week",
            "who": "me", "later": written, "reason": "after the frost"}
    python, ours = hunt.answers(declared, [plan], {"turn": "What is due today?"}, fields)
    assert written in json.dumps(python["agenda"]), python["agenda"]
    assert ours is not None, hunt.counts
    assert not (found := harness.difference(python, ours)), found


def test_a_recall_with_a_purpose_shows_the_collections_that_python_shows(hunt):
    """The person asks for the tide log, and the agent names a purpose. Python then shows no ledger and says that memory
    could not search everything. An engine that shows the ledger says nothing of a gap."""
    python, ours = hunt.answers("", [{"label": "Visit one", "day": "2030-02-14"}],
                                {"turn": "Tide Log", "purpose": "planning"})
    assert ours is None or not (found := harness.difference(python, ours)), found


ZONES = ("Europe/Berlin", "America/Santiago", "Australia/Lord_Howe", "Asia/Kathmandu", "Pacific/Kiritimati",
         "Etc/GMT+12", "Africa/Casablanca", None)
NOWS = ("2030-02-14T23:15:40", "2029-12-31T23:59:59", "2030-01-01T00:00:00", "2028-02-29T12:00:00",
        "2030-03-31T00:59:59", "2030-10-27T01:00:00", "2027-01-01T04:59:59")
PEOPLE = ("Mara Quillon", "Ivel Brask", "Zoë Va\u0308nt", "Dr. J. Orr-Lind", "Oona O’Dell", "Лев Морев")
TITLES = ("Tide Log", "Berth Ledger", "Lamp Oil v2.1", "Cafe\u0301 Tab", "Café Tab", '"Work: Plan"', "יומן נמל",
          "A " + "very " * 30 + "long log", "Tide Log")
TEXTS = ("calm", "rough", "me", "", " ", "long remark " * 60, "one,\r\ntwo", "e\u0301clair ☃", "שלום", 'a "b" \\ c', "null")


class World:
    """A random small vault and random requests, the same for the same seed."""

    def __init__(self, seed: int) -> None:
        self.pick = random.Random(seed)
        self.people = [(name, day.key(800 + PEOPLE.index(name))) for name in self.pick.sample(PEOPLE, 3)]
        self.titles: list[str] = []
        self.moment()

    def moment(self) -> None:
        """A day at an edge: of a year, of a change of the clocks, or a second from the owner's midnight."""
        pick = self.pick
        self.now, self.zone = dt.datetime.fromisoformat(pick.choice(NOWS)).replace(tzinfo=dt.UTC), pick.choice(ZONES)
        if pick.random() < 0.5:
            local = self.now.astimezone(ZoneInfo(self.zone or "UTC"))
            midnight = dt.datetime(local.year, local.month, local.day, tzinfo=local.tzinfo)
            self.now = midnight.astimezone(dt.UTC) + dt.timedelta(seconds=pick.choice((-1, 0, 1)))

    def date(self) -> str:
        today = self.now.astimezone(ZoneInfo(self.zone or "UTC")).date()
        chosen = today + dt.timedelta(self.pick.choice((-400, -9, -2, -1, 0, 0, 0, 1, 2, 7, 8, 9, 366)))
        return chosen.strftime(self.pick.choice(("%Y-%m-%d",) * 6 + ("%Y%m%d", "%G-W%V-%u")))

    def value(self, kind: str):
        pick = self.pick
        name, ident = pick.choice(self.people)
        return {"string": lambda: pick.choice(TEXTS), "enum": lambda: pick.choice(("booked", "cancelled")),
                "number": lambda: pick.choice((0.1, -0.3, 1e21, 1e-7, 3, 2.675, round(pick.uniform(-99, 99), 2))),
                "date": self.date, "link": lambda: pick.choice((f"evermatter://memory/{ident}", f"[[{name}]]")),
                "datetime": lambda: self.date() + pick.choice(("T00:00:00Z", "T23:59:59.999+11:00", " 18:15:00-03:30")),
                }[kind]()

    def collection(self, at: int) -> tuple[str, str, list[dict], str]:
        """A ledger's manifest, folder, rows and identity."""
        pick, planning, ident = self.pick, self.pick.random() < 0.4, day.key(500 + at)
        kinds = {"title" if planning else "label": "string"}
        if planning:
            core = ("kind", "status", "lifecycle", "priority", "commitment", "horizon", "health", "parent", "area")
            kinds |= dict.fromkeys(core, "string")
        kinds |= {name: kind for name, kind in (
            ("day", "date"), ("seen", "datetime"), ("later", "date"), ("who", "string"), ("phase", "enum"),
            ("person", "link"), ("amount", "number")) if pick.random() < 0.8}
        dates = [name for name in ("day", "seen", "later") if name in kinds]
        declared = ""
        if dates:
            roles = {pick.choice(("starts", "ends", "due")): pick.choice(dates), "due": pick.choice(dates)}
            if "phase" in kinds:
                roles |= {"state": "phase", "closed_states": "[cancelled]"}
            declared += "dated: {" + ", ".join(f"{role}: {name}" for role, name in roles.items()) + "}\n"
            if planning and "who" in kinds:
                declared += f"follow_up:\n  owner: who # a remark\n  vault_owner: ['me']\n  deferred_until: {pick.choice(dates)}\n"
        if not planning and {"person", "amount"} <= kinds.keys():
            order = f", order: {dates[0]}, show: [{dates[-1]}]" if dates else ""
            declared += f"subject: {{field: person, measure: amount{order}, recent: {pick.randrange(4)}}}\n"
            declared += "claims:\n  terms: [owes, lent, Borrowed-sums]\n"
        declared += pick.choice(("", "view_mode: summary\n", "# a note\n\n"))
        fields = {name: "{type: enum, enum: [booked, cancelled]}" if kind == "enum" else f"{{type: {kind}}}"
                  for name, kind in kinds.items()}
        lead = next(iter(fields))
        fields[lead] = "{type: string, required: true}"
        title = pick.choice(TITLES)
        self.titles.append(title.strip('"'))
        rows = []
        for number in range(pick.choice((0, 3, 6, 9))):
            row = {name: self.value(kind) for name, kind in kinds.items() if name in FIELDS or pick.random() < 0.7
                   if name in ("day", "seen", "later", "who", "phase", "person", "amount")}
            row[lead] = pick.choice(("Row", "e\u0301clair", "שורה", "long " * 40)) + f" {number}"
            if planning:
                row |= pick.choice(({"status": "candidate"}, {"status": "waiting"}, {"status": "cancelled"},
                                    {"kind": "outcome", "status": "active", "commitment": "committed", "horizon": "week"}))
            rows.append(row)
        text = ledger(ident, title, declared, fields)
        return text.replace("\n", "\r\n") if pick.random() < 0.1 else text, f"Folder {at}", rows, ident

    def pages(self) -> dict[str, str]:
        pick, pages = self.pick, {}
        for name, ident in self.people:
            alias = f"aliases: [{json.dumps(name.split()[0], ensure_ascii=False)}]\n" if pick.random() < 0.7 else ""
            text = person(name, ident, alias, pick.choice(("active", "active", "superseded", "archived")))
            pages[f"{day.PEOPLE}/{name}.md"] = text.replace("\n", "\r\n") if pick.random() < 0.2 else text
        if pick.random() < 0.2:
            name = self.people[0][0]
            pages[f"Knowledge Base/Entities/Concepts/{name}.md"] = person(name, day.key(890)).replace("person", "concept")
        link = pick.choice([*self.titles, "Folder 0", "Records/Folder 0/_collection", "Nowhere at all"])
        pages["Knowledge Base/Notes/Insights/Mooring Plan.md"] = (
            f"---\ntype: insight\nevermatter_id: {day.key(880)}\nstatus: active\n---\n\n# Mooring Plan\n\nSee [[{link}]].\n")
        return pages

    def requests(self, count: int) -> list[dict]:
        pick, made = self.pick, []
        for _ in range(count):
            (one, _), (two, _), log = pick.choice(self.people), pick.choice(self.people), pick.choice(self.titles)
            turn = pick.choice((f"What does {one} owe me?", f"What do {one} and {two} owe?", log, f"What does the {log} say?",
                                f"loans of {one}", "What is due today?", " and ".join(self.titles), f"{one.upper()} OWES",
                                "Mooring Plan", f"Has {one.split()[0]} lent boxes?", f"{log.lower()} {two.lower()}"))
            made.append({"turn": turn, "max_chars": pick.choice((900, 1500, 2500, 4000, 8000, 16000, 40000))})
        return made


def seeds() -> list[int]:
    first, _, count = os.environ.get("EVERMATTER_HUNT_SEEDS", "4:1").partition(":")
    return list(range(int(first), int(first) + int(count or 1)))


@pytest.mark.parametrize("seed", seeds())
def test_a_generated_vault_reads_the_same_on_both_sides(hunt, seed):
    """Holds the generator: a random vault and random requests, whose replies are equal or refused by name."""
    world, wrong = World(seed), []

    async def scenario() -> None:
        def build() -> None:
            for at in range(world.pick.choice((2, 3))):
                text, folder, rows, ident = world.collection(at)
                hunt.ledger(text, folder, rows, ident)

        await asyncio.to_thread(build)
        await hunt.settle(world.pages())
        for _ in range(int(os.environ.get("EVERMATTER_HUNT_ROUNDS", "1"))):
            for at, args in enumerate(world.requests(16)):
                if at % 4 == 0:
                    world.moment()
                    hunt.now, hunt.zone = world.now, world.zone
                python, ours = await hunt.ask(args)
                if ours is not None and (found := harness.difference(python, ours)):
                    wrong.append((args, str(hunt.now), hunt.zone, found))

    hunt.run(scenario)
    print(f"seed {seed}: {dict(hunt.counts)}")
    assert not wrong, "\n".join(map(str, wrong))
    # A manifest with the line ends of Windows leaves each recall of its vault to Python.
    assert hunt.counts["served"] or set(hunt.counts) >= {"refused:collection_shape"}, hunt.counts
