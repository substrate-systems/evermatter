"""An outside review of the recall that answers from an older index: what it found, and what no other test notices.

Python is the oracle, as in ``test_recall_behind``, whose held service this file uses. The first part holds one test for
each defect that it found. The second part holds the tests for changes to the engine that every other test let pass. The
last part is a generator: many pages of which few change, and turns that say the changed names in other ways.
``EVERMATTER_HUNT_SEED`` and ``EVERMATTER_HUNT_SECONDS`` give it a longer run.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sqlite3
import sys
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

sys.path[:0] = [folder for folder in (str(Path(__file__).parents[1] / "tests"), str(Path(__file__).parent))
                if folder not in sys.path]

import conftest  # noqa: E402
import test_recall_hunt as hunting  # noqa: E402
import test_recall_parity as harness  # noqa: E402
from _public_call import public_call  # noqa: E402
from test_read_page_parity import call  # noqa: E402
from test_recall_behind import (  # noqa: E402
    APART,
    ONE,
    PAGES,
    PRODUCTS,
    Held,
    _page,
    catalogued,
    held,  # noqa: F401
)
from test_recall_parity import (  # noqa: E402
    LEDGER,
    NOTES,
    at_one_time,
    built_engine,  # noqa: F401
    compact,
    coordinator_url,  # noqa: F401
    difference,
    engine,  # noqa: F401
    indexed,
    ledger,
    packets,  # noqa: F401
    published,
    register,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_key,
    vault_root,  # noqa: F401
)

from evermatter import (  # noqa: E402
    commands,
    context_catalogue,
    context_views,
    due_state,
    recall_summary,
    working_set_index,
    writer_lease,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402

# CI runs this folder with `-p conftest`. A run without it takes the suite's fixtures from here.
globals().update({name: made for name, made in vars(conftest).items()
                  if type(made).__name__ == "FixtureFunctionDefinition" and name not in globals()})

pytestmark = pytest.mark.timeout(550)

PROJECTS = "Knowledge Base/_Schema/project-keys.yaml"
TOPICS = "Knowledge Base/_Schema/source-taxonomy.yaml"
#: The day of a note that no other page of these tests bears.
OF_ITS_OWN = "2026-11-11"


def index_follows(root: Path) -> None:
    """The first of the two jobs after a save. The catalogue stays as it was."""
    working_set_index.WorkingSetIndex(root).rebuild(freshness_stamp=store_key(root))


def revision(key: str) -> int:
    return int(key.split("'store:")[1].split(":")[0])


async def says(held: Held, args: dict) -> str:  # noqa: F811
    """All that the engine says to this recall. Nothing where it leaves the recall to Python."""
    _packet, served = await held.both(args)
    assert served is not None, args
    return "" if served.reply is None else compact(served.reply)


# ------------------------------------------------------------------------------------------------ what it found


@ONE
def test_a_restored_store_shows_no_name_that_it_never_had(held):  # noqa: F811
    """A person brings a vault back from this morning's copy and goes on writing. The recall then calls a product by the
    name that it was given after the copy, which no page of the vault bears.

    The recorded state of the index names a revision, and nothing of the store that it counts in. Once the restored
    store has counted past it, `trail.revision` takes the state for one of this store, and the change log of this store
    does not tell of the pages that changed in the other one. Python compares each page by its hash and shows the name
    of now."""
    root, kettle = held.root, f"{PRODUCTS}/Tar kettle.md"

    async def scenario() -> None:
        await held.write(PAGES)
        store = connection.store_path(root)
        copy = store.with_name("morning-copy")

        def copied(source: Path, target: Path) -> None:
            with closing(sqlite3.connect(source)) as one, closing(sqlite3.connect(target)) as other:
                one.backup(other)

        await asyncio.to_thread(copied, store, copy)
        await held.write({kettle: PAGES[kettle].replace("# Tar kettle", "# Pitch cauldron")})
        await asyncio.to_thread(indexed, root)
        recorded = await asyncio.to_thread(store_key, root)
        assert "Pitch cauldron" in await says(held, APART), "control: the vault holds the new name"

        await asyncio.to_thread(copied, copy, store)
        for at in range(40):
            if revision(await asyncio.to_thread(store_key, root)) > revision(recorded):
                break
            await held.write({f"{NOTES}/tide-mark-{at}.md": _page(f"Slate {at}", "The water stood here.")})
        packet, served = await held.both(APART)
        assert "Tar kettle" in compact(packet) and "Pitch cauldron" not in compact(packet), "control: Python"
        assert served.reply is None or "Pitch cauldron" not in compact(served.reply), served.reply["map"]

    held.run(scenario)


@ONE
@pytest.mark.parametrize("ending", ("md", "MD"))
def test_a_topic_does_not_bear_the_day_of_a_deleted_note(held, ending):  # noqa: F811
    """A person deletes the only note about a topic. The map goes on listing the topic, with the day of that note.

    A topic has no page of its own, so nothing asks the trail about the pages that it stands for. Python gives the same
    line, so a comparison of the two never tells."""
    root, note = held.root, f"{NOTES}/reed-bed.{ending}"

    async def scenario() -> None:
        await held.write(PAGES | {
            TOPICS: "schema_version: 1\ndomains:\n  games: {label: Reed games}\n",
            note: _page("Reed bed", "Reeds stand in it.", topics="[games]").replace("2026-09-10", OF_ITS_OWN)})
        await asyncio.to_thread(indexed, root)
        assert OF_ITS_OWN in await says(held, APART), "control: the topic bears the day of its note"
        await held.save("manage_memory_file", {
            "operation": "delete", "path": note, "confirm": True, "force_orphan": True})
        assert OF_ITS_OWN not in await says(held, APART), "before the first job"
        await asyncio.to_thread(index_follows, root)
        assert OF_ITS_OWN not in await says(held, APART), "between the two jobs"

    held.run(scenario)


@ONE
def test_a_removed_project_leaves_the_recall_with_the_index(held):  # noqa: F811
    """A person takes a project off the list. Until the index has followed, the engine leaves each recall to Python for
    that. Once it has, and the catalogue has not, the recall lists the project again.

    `anchors::misbuilt` compares the projects of the index alone. The catalogue has them from the index of before, and
    the trail counts pages, of which the list of the projects is none."""
    # The map cuts its last entries, and a project without a date is one of them. So the reply has room for all of them.
    root, roomy = held.root, {**APART, "max_chars": 8_000}
    listed = ("projects:\n  northern-corridor:\n    folder: Northern Corridor\n    category: logistics\n",
              "  kelp-farm:\n    folder: Kelp Farm\n    category: sea\n")

    async def scenario() -> None:
        await held.write(PAGES | {PROJECTS: "".join(listed)})
        await asyncio.to_thread(indexed, root)
        assert "Kelp Farm" in await says(held, roomy), "control: the project is on the map"
        await held.write({PROJECTS: listed[0]})
        await held.left(roomy, "control: the index has the projects of before")
        await asyncio.to_thread(index_follows, root)
        assert "Kelp Farm" not in await says(held, roomy), "the catalogue has the projects of before"
        await asyncio.to_thread(catalogued, root, await asyncio.to_thread(store_key, root))
        assert "Kelp Farm" not in await says(held, roomy), "control: both have followed"

    held.run(scenario)


# ------------------------------------------------------------------------------------ what no other test notices


async def same_or_left(held: Held, args: dict, what: str) -> dict:  # noqa: F811
    """Python's packet. The engine gives the same one, or leaves the recall to Python."""
    packet, served = await held.both(args)
    assert packet is not None, (what, args)
    found = "" if served.reply is None else difference(packet, at_one_time(packet, served.reply))
    assert not found, f"{what}: {args}\n{found[:3000]}"
    return packet


@ONE
@pytest.mark.parametrize("ending", ("md", "MD"))
def test_a_turn_that_says_what_a_page_is_called_now_gets_that_page(held, ending):  # noqa: F811
    """The products that change are too old for the short map of these recalls, so that the words of the turn alone lead
    to them. Catches an engine that knows only the names that the index has, and answers as if the vault had no such
    page. Python reads the page again and names it."""
    root, day = held.root, "2026-01-02"

    def product(name: str, body: str, *extra: str) -> str:
        page = _page(name, body, "note").replace("2026-09-10", day)
        return page.replace("status: active\n", "\n".join(("status: active", *extra, "")))

    #: What is new, the file, the page of before, the page of now, and a turn that says only what is new.
    cases = (
        ("a heading", "Copper gauge", product("Copper gauge", "It reads low."),
         product("Marrow lantern", "It reads low."), "What about the Marrow lantern?"),
        ("an alias", "Sable derrick", product("Sable derrick", "It lifts."),
         product("Sable derrick", "It lifts.", 'aliases: ["Wicker trellis"]'), "What about the Wicker trellis?"),
        ("a title of its own", "Orrin spindle", product("Orrin spindle", "It turns."),
         product("Orrin spindle", "It turns.", "title: Velvet anvil"), "What about the Velvet anvil?"),
        ("one word of two said", "Umber quern", product("Umber quern", "It grinds."),
         product("Foghorn pulley", "It grinds."), "What about the fog horn?"),
        ("a name without spaces", "Ochre mangle", product("Ochre mangle", "It rolls."),
         product("\u6e2f\u53e3\u5009\u5eab", "It rolls."), "\u6e2f\u53e3\u5009\u5eab\u306b"),
    )
    person, kin = "Knowledge Base/Entities/People/Hazel Trestle.md", {"entity_type": "person", "relationship": "brother"}

    async def scenario() -> None:
        await held.write(PAGES | {f"{PRODUCTS}/{file}.{ending}": before for _, file, before, _, _ in cases} | {
            person: _page("Hazel Trestle", "They mend nets.", "entity", entity_type="person").replace("2026-09-10", day)})
        await asyncio.to_thread(indexed, root)
        await held.write({f"{PRODUCTS}/{file}.{ending}": now for _, file, _, now, _ in cases} | {
            person: _page("Hazel Trestle", "They mend nets.", "entity", **kin).replace("2026-09-10", day)})
        for phase in ("before the first job", "between the two jobs"):
            for what, file, _, _, turn in (*cases, ("a relationship", "Hazel Trestle", "", "", "When does my brother come?")):
                packet = await same_or_left(held, {"turn": turn, "max_chars": 1_500}, f"{what}, {phase}")
                # Until a build has counted the words of a new name, one of them alone reaches nothing.
                known = what != "one word of two said" or phase == "between the two jobs"
                assert not known or file in compact(packet), f"control: Python names it by {what}, {phase}"
            await asyncio.to_thread(index_follows, root)

    held.run(scenario)


@ONE
def test_the_older_of_the_two_files_decides_what_changed(held):  # noqa: F811
    """Each of the two files stands still in turn while the other has followed. Catches an engine that counts the
    changes since the newer one, and shows a product under the name that it had."""
    root, kettle, turn = held.root, f"{PRODUCTS}/Tar kettle.md", {"turn": "What does the Tar kettle hold?"}

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(indexed, root)
        await held.write({kettle: PAGES[kettle].replace("# Tar kettle", "# Pitch cauldron")})
        await asyncio.to_thread(index_follows, root)
        for args in (APART, turn):
            packet = await same_or_left(held, args, "the catalogue is older")
            assert "\"Tar kettle\"" not in compact(packet), "control: Python reads the page again"
        await asyncio.to_thread(indexed, root)
        await held.write({kettle: PAGES[kettle]})
        await asyncio.to_thread(catalogued, root, await asyncio.to_thread(store_key, root))
        for args in (APART, turn):
            packet = await same_or_left(held, args, "the index is older")
            assert "Pitch cauldron" not in compact(packet), "control: Python reads the page again"

    held.run(scenario)


@ONE
def test_a_plan_item_that_changed_leaves_in_its_old_words(held, monkeypatch):  # noqa: F811
    """An item of a plan gets another title and is then finished. After each, the index alone has followed. Catches a map
    with the title of before, or with an item that is done."""
    from test_agenda import dated_plan
    from test_collection_store_writer import manifest_path

    # Most of the packet is the map's, so that it has room for the item. The engine is told this share too.
    monkeypatch.setattr(context_views, "TURN_SLICE_SHARE", 0.15)
    root, path, turn = held.root, manifest_path("planning"), {**APART, "max_chars": 8_000}
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "plan_memory")

    def ask(action: str, **args) -> dict:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            reply = writer_lease.invoke_command(command, root, action=action, **args)
        assert not reply.get("error"), reply
        published(root)
        return reply

    def planned() -> None:
        ask("create", manifest_path=path, why="An invented plan",
            manifest_text=dated_plan().replace("strategy: markdown-items", "strategy: sqlite"))
        ask("add", collection=path, why="An invented plan", item={
            "title": "Sweep the bench", "kind": "outcome", "status": "planned", "commitment": "committed",
            "horizon": "week"})
        importer.Importer(root).import_paths([path])

    def becomes(**changes: str) -> None:
        [row] = ask("query", collection=path)["rows"]
        ask("update", collection=path, item_id=row["id"], why="It changed.", changes=changes)

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(planned)
        await held.read()
        await asyncio.to_thread(indexed, root)
        assert "Sweep the bench" in compact((await held.same(turn))["map"]), "control: the item is on the map"
        for before, changes in (("Sweep the bench", {"title": "Scrub the trestle"}),
                                ("Scrub the trestle", {"status": "completed"})):
            await asyncio.to_thread(lambda now=changes: becomes(**now))
            await asyncio.to_thread(index_follows, root)
            packet = await same_or_left(held, turn, str(changes))
            assert before not in compact(packet["map"]) and packet["map"]["stale"], "control: Python compares the item"
            await asyncio.to_thread(catalogued, root, await asyncio.to_thread(store_key, root))
            assert before not in compact((await held.same(turn))["map"])

    held.run(scenario)


@ONE
def test_a_collection_that_changed_leaves_in_its_old_name(held, register):  # noqa: F811
    """A collection gets another title, and the index alone has followed. Its manifest moves no state of the store.
    Catches a map with the title that the catalogue still has."""
    root, path = held.root, f"{LEDGER}/_collection.md"
    register(path, ledger("Beacon ledger", "", "a1"), [{"night": "2026-09-01", "keeper": "Marit"}])
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "record_memory")

    def ask(action: str, **args) -> dict:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            reply = writer_lease.invoke_command(command, root, action=action, collection=path, **args)
        assert not reply.get("error"), reply
        return reply

    def renamed() -> None:
        ask("revise", manifest_text=ledger("Foghorn register", "", "a1"), why="It changed.",
            **ask("inspect")["lifecycle_guards"])
        published(root)

    async def scenario() -> None:
        await asyncio.to_thread(harness.seed, root, PAGES)
        await held.read()
        await asyncio.to_thread(indexed, root)
        assert "Beacon ledger" in compact((await held.same(APART))["map"]), "control: the collection is on the map"
        await asyncio.to_thread(renamed)
        for phase in ("before the first job", "between the two jobs"):
            packet = await same_or_left(held, APART, phase)
            assert '"title":"Beacon ledger"' not in compact(packet["map"]), "control: Python reads the manifest again"
            await asyncio.to_thread(index_follows, root)

    held.run(scenario)


@ONE
def test_the_state_of_an_index_at_the_same_revision_is_its_own(held):  # noqa: F811
    """The store's rows can move without a commit of a page, so the index and the store can be at one revision and still
    be two states. Catches a reply that is marked as older and names the state of now."""
    root = held.root

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(indexed, root)
        live = await asyncio.to_thread(store_key, root)
        rows = live.split("'store:")[1].split(":")[1]
        earlier = live.replace(rows, "0" * len(rows))
        assert earlier != live and revision(earlier) == revision(live)
        with closing(sqlite3.connect(working_set_index.sidecar_path(root))) as index, index:
            index.execute("UPDATE index_meta SET value = ? WHERE key = 'freshness_key'", (earlier,))
        await held.older(APART, earlier)

    held.run(scenario)


@ONE
def test_a_page_that_every_recall_read_leaves_every_recall(held):  # noqa: F811
    """A stance, a profile and a skill are taken back, and the turn names none of them. Catches an engine that asks only
    what the page is now, and gives a rule that no longer holds with every reply."""
    root = held.root
    spoken = {
        "a stance": (f"{NOTES}/plain-speech.md", _page("Plain speech", "Short words are best.", stance="true"),
                     _page("Plain speech", "Short words are best.")),
        "a profile": ("Knowledge Base/Notes/Profiles/net-loft.md", _page("Net loft", "Nets hang dry.", "profile"),
                      _page("Net loft", "Nets hang dry.")),
        "a skill": ("Knowledge Base/Skills/net-mending/SKILL.md",
                    "---\nname: net-mending\ndescription: Use when a net is torn.\ntype: procedure\nstatus: active\n---\n\n"
                    "# Net mending\n\nTie it.\n", None),
    }

    async def scenario() -> None:
        await held.write(PAGES | {path: before for path, before, _ in spoken.values()})
        for what, (path, _, now) in spoken.items():
            await asyncio.to_thread(indexed, root)
            await held.same(APART)
            if now is None:
                await held.save("manage_memory_file", {
                    "operation": "delete", "path": path, "confirm": True, "force_orphan": True})
            else:
                await held.write({path: now})
            await same_or_left(held, APART, f"{what}, before the first job")
            await asyncio.to_thread(index_follows, root)
            await same_or_left(held, APART, f"{what}, between the two jobs")

    held.run(scenario)


# ------------------------------------------------------------------------------------------------ the generator

COLOURS = ("Amber", "Birch", "Cobalt", "Dapple", "Ember", "Fennel", "Garnet", "Hazel", "Indigo", "Juniper", "Kestrel",
           "Linden", "Mallow", "Nettle", "Ochre", "Poplar", "Quartz", "Russet", "Sorrel", "Thistle", "Umber", "Violet")
THINGS = ("Anvil", "Bellows", "Capstan", "Derrick", "Easel", "Funnel", "Gantry", "Hopper", "Ingot", "Jigsaw", "Kettle",
          "Loom", "Mangle", "Nozzle", "Orrery", "Pulley", "Quern", "Ratchet", "Spindle", "Trestle", "Urn", "Vise")
#: A page ends in any letter case, and a few here do.
ENDINGS = ("md",) * 7 + ("MD",)
PLACES = ("Works", "Yard", "Store", "Line", "Annex", "Relay", "Depot")
UNSPACED = ("\u6e2f\u53e3\u5009\u5eab", "\u5317\u65b9\u5009\u5eab", "\u6771\u4eac\u5de5\u623f")
KIN = ("brother", "coordinator", "wife", "colleague", "friend")
FILLING = ("soot", "runner", "shutter", "dusk", "brass", "hinge", "mooring", "barge", "crane", "rope", "tide", "stock")
TURNS = ("Tell me about {}.", "What are the {} rules?", "{} and {}", "What is the status of {}?", "{}", "Draft it", "Thanks!",
         "When does {} open?", "compare {} with {}", "Review it", "What did we decide about {}?")
CHANGES = ("new", "new", "title", "alias", "kin", "status", "summary", "date", "type", "body", "replaced", "move", "delete",
           "made again", "topic", "written back", "stance", "profile")


class Shelf:
    """The pages of a random vault with names of their own, the changes to them, and the turns about them."""

    def __init__(self, seed: int) -> None:
        self.rng, self.pages, self.titles, self.lots = random.Random(seed), {}, {}, 0
        #: The titles of the pages that changed since both files were built.
        self.hot: list[str] = []

    def name(self) -> str:
        rng = self.rng
        while True:
            one, other, place = rng.choice(COLOURS), rng.choice(THINGS), rng.choice(PLACES)
            name = rng.choice((*(f"{one} {other}",) * 5, *(f"{one} {other} {place}",) * 2, f"{one}-{other.lower()} {place}",
                               f"{one}{other.lower()} {place}", rng.choice(UNSPACED)))
            if name not in self.titles.values() and name not in self.hot:
                return name

    def words(self) -> str:
        """A few words with one that no other text has, so that a reply that shows them tells from which text."""
        self.lots += 1
        return " ".join((*(self.rng.choice(FILLING) for _ in range(self.rng.randint(2, 7))), f"lot{self.lots}q"))

    def link(self) -> str:
        return f"[[{self.rng.choice(list(self.pages))[:-3]}|this]]" if self.pages else "nothing"

    def put(self, path: str | None = None) -> str:
        rng, title = self.rng, self.name()
        front = {"type": "insight", "status": "active", "updated": f"2026-{rng.randint(1, 11):02}-{rng.randint(1, 28):02}"}
        kind, folder = rng.choice(("thing", "thing", "thing", "person", "firm", "note", "note")), NOTES
        if kind == "thing":
            folder, front["type"] = f"Knowledge Base/{rng.choice(('Products', 'Systems', 'Projects'))}", "note"
        elif kind == "person":
            folder, front["type"], front["entity_type"] = "Knowledge Base/Entities/People", "entity", "person"
        elif kind == "firm":
            folder, front["type"], front["entity_type"] = "Knowledge Base/Entities/Organizations", "entity", "organization"
        for key, chance, value in (
            ("relationship", 0.6 * (kind == "person"), rng.choice(KIN)),
            ("aliases", 0.3, json.dumps([self.name()], ensure_ascii=False)),
            ("topics", 0.3, rng.choice(("[games]", "[ops]"))),
            ("summary", 0.25, self.words()),
            ("superseded_by", 0.08, json.dumps(self.link())),
        ):
            if rng.random() < chance:
                front[key] = value
        if kind == "thing" and rng.random() < 0.3:
            del front["status"]  # its state then comes from the notes that it is linked with
        path = path or f"{folder}/{rng.choice((title, title.replace(' ', '-').lower()))}.{rng.choice(ENDINGS)}"
        units = "\n".join(f"- [{rng.choice(('rule', 'preference', 'decision', 'finding'))}] {self.words()} #soot"
                          for _ in range(rng.randint(1, 3)))
        self.titles[path] = title
        self.pages[path] = (
            f"---\nevermatter_id: {uuid.UUID(int=rng.getrandbits(128), version=4)}\n"
            + "".join(f"{key}: {value}\n" for key, value in front.items())
            + f"---\n\n# {title}\n\n## Summary\n\n{self.words().capitalize()}. See {self.link()}.\n\n## Observations\n\n{units}\n")
        return path

    def texts(self) -> set[str]:
        return set(re.findall(r"lot\d+q", " ".join(self.pages.values())))

    def said(self, name: str) -> str:
        words = name.split()
        return self.rng.choice((
            name, name.lower(), name.upper(), f"{name}s", f"{name}'s", words[0], words[-1], "".join(words), "-".join(words),
            "".join(word[0] for word in words).upper(), name.replace("-", " ").lower(), f"{name}\u306b", f"[[{name}]]"))

    def request(self, token: str | None) -> dict:
        rng = self.rng

        def thing() -> str:
            pick = rng.random()
            if pick < 0.3 and self.hot:
                return self.said(rng.choice(self.hot))
            return f"my {rng.choice(KIN)}" if pick > 0.93 else self.said(rng.choice(list(self.titles.values())))

        shape = rng.choice(TURNS)
        args: dict = {"turn": shape.format(*(thing() for _ in range(shape.count("{}"))))}
        if rng.random() < 0.6:
            args["max_chars"] = rng.choice((400, 500, 600, 800, 1_200, 2_000, 9_000, rng.randint(400, 4_000)))
        if rng.random() < 0.4:
            args["conversation"] = rng.choice((
                {"focus": f"What about {thing()}?"}, {"recent": [{"role": "user", "text": f"It is about {thing()}."}]},
                {"focus": f"What about {thing()}?", "refs": [rng.choice(list(self.pages))]}))
            if rng.random() < 0.4:
                args["trigger"] = "task_refresh"
        if rng.random() < 0.08:
            args["response_detail"] = "full"
        if token and rng.random() < 0.25:
            args["continuity"] = token
        return args

    async def change(self, held: Held, tally: Counter) -> None:  # noqa: F811
        """One change of a kind that people make."""
        rng, kind = self.rng, self.rng.choice(CHANGES)
        path = rng.choice(list(self.pages))
        text, title = self.pages[path], self.titles[path]
        tally[f"change: {kind}"] += 1
        self.hot.append(title)

        def field(key: str, value: str | None, page: str = text) -> str:
            page = re.sub(rf"(?m)^{key}: .*\n", "", page, count=1)
            return page if value is None else page.replace("---\n", f"---\n{key}: {value}\n", 1)

        fields = {"alias": ("aliases", json.dumps([new := self.name()], ensure_ascii=False)),
                  "kin": ("relationship", rng.choice((*KIN, None))), "summary": ("summary", self.words()),
                  "status": ("status", rng.choice(("superseded", "archived", "draft", "active", None))),
                  "date": ("updated", f"2026-12-0{rng.randint(1, 9)}"), "topic": ("topics", rng.choice(("[games]", None))),
                  "type": ("type", rng.choice(("insight", "note", "decision"))), "stance": ("stance", "true"),
                  "profile": ("type", "profile")}
        if kind in fields:
            self.pages[path] = field(*fields[kind])
            self.hot.append(new)
        elif kind == "new":
            path = self.put()
        elif kind == "title":
            self.pages[path], self.titles[path] = text.replace(f"# {title}\n", f"# {new}\n"), new
            self.hot.append(new)
        elif kind == "body":
            self.pages[path] = f"{text}\n- [rule] {self.words()} #soot\n"
        elif kind == "replaced":
            self.pages[path] = field("superseded_by", json.dumps(self.link()), field("status", "superseded"))
        elif kind == "written back":
            await held.write({path: f"{text}\nMore.\n"})
        else:
            moved = str(Path(path).with_name(f"{new}.{rng.choice(ENDINGS)}"))
            operation = {"operation": "move", "old_path": path, "new_path": moved} if kind == "move" else {
                "operation": "delete", "path": path, "confirm": True, "force_orphan": True, "force_superseded": True}
            reply = await held.client.call_tool(*public_call("manage_memory_file", operation), raise_on_error=False)
            if reply.is_error or (reply.structured_content or {}).get("error"):
                tally["change refused"] += 1
                return
            await held.read()
            del self.pages[path], self.titles[path]
            if kind == "move":
                self.pages[moved], self.titles[moved] = text, title
                return
            if kind == "delete":
                return
            self.put(path)
        self.hot.append(self.titles[path])
        await held.write({path: self.pages[path]})


def states(root: Path) -> tuple[str, ...]:
    """What the store, the index and the catalogue say of themselves."""
    with (closing(sqlite3.connect(working_set_index.sidecar_path(root))) as index,
          closing(sqlite3.connect(context_catalogue.sidecar_path(root))) as catalogue):
        read = dict(catalogue.execute("SELECT key, value FROM catalogue_meta WHERE key IN ('freshness_key', 'activation_token')"))
        [key] = index.execute("SELECT value FROM index_meta WHERE key = 'freshness_key'").fetchone()
    now = json.dumps(list(working_set_index.WorkingSetIndex(root).token()))
    return store_key(root), key, read["freshness_key"], read["activation_token"], now


@ONE
def test_random_changes_of_few_pages_among_many(held):  # noqa: F811
    """Whole replies after each kind of change, before the first job, between the two, and with only the catalogue
    followed. A fault is a reply that differs from Python's, one that shows a text or a title that no page has any more, a mark or
    a sentence that does not fit the two files, and a state that neither of them records."""
    seed = int(os.environ.get("EVERMATTER_HUNT_SEED", 1))
    seconds = float(os.environ.get("EVERMATTER_HUNT_SECONDS", 15))
    root, shelf, tally, found = held.root, Shelf(seed), Counter(), []
    rng, sentence = shelf.rng, recall_summary._LIMIT_STALE

    def faults(packet: dict, reply: dict, held_by: tuple[str, ...], had: set[str]) -> list[str]:
        live, index, catalogue, mirrored, token = held_by
        older = live != index or live != catalogue or mirrored != token
        state, said = reply["generation"], compact(reply)
        wrong = {
            "it differs": difference(packet, at_one_time(packet, reply)),
            "a text that is gone": sorted(lot for lot in had - shelf.texts() if lot in said),
            "a name that is gone": [name for name in shelf.hot if name not in shelf.titles.values()
                                    and f'"title":{json.dumps(name, ensure_ascii=False)}' in said],
            "the mark": (state.get("index_stale") is True) != older or reply["map"]["stale"] != older,
            "the state": state["freshness_key"] not in (index, catalogue),
            "the sentence": (reply.get("limits") or []).count(sentence) != older,
        }
        return [f"{name}: {what}"[:2_000] for name, what in wrong.items() if what]

    async def asked(phase: str, turns: int, had: set[str]) -> None:
        token = None
        for _ in range(turns):
            args = shelf.request(token)
            for _again in range(3):
                # Python leaves out what a busy process has not built yet. Only a fault that stays counts.
                before = await asyncio.to_thread(states, root)
                packet, served = await held.both(args)
                steady = await asyncio.to_thread(states, root) == before
                if packet is None or served.reply is None:
                    tally[f"{phase}, left: {served and served.reason}"] += 1
                    break
                wrong = faults(packet, served.reply, before, had)
                if steady and not wrong:
                    token = served.reply["continuity"]
                    older = served.reply["generation"].get("index_stale") is True
                    tally[f"{phase}, served from {'older' if older else 'current'} rows"] += 1
                    tally["older"] += older
                    break
            else:
                tally["moved while asked" if not steady else "found"] += 1
                if steady:
                    found.append(f"{phase} {shelf.hot} {args}\n" + "\n".join(wrong))

    async def scenario() -> None:
        await call(held.client, "create_note", hunting.FIRST_NOTE)
        for _ in range(rng.randint(18, 32)):
            shelf.put()
        await held.write(shelf.pages | {
            TOPICS: "schema_version: 1\ndomains:\n  games: {label: Games}\n  ops: {label: Ops}\n"})
        until = time.monotonic() + seconds
        while time.monotonic() < until or not tally["older"] and tally["rounds"] < 12:
            tally["rounds"] += 1
            await asyncio.to_thread(due_state.reconcile, root)
            await asyncio.to_thread(indexed, root)
            shelf.hot, had = [], shelf.texts()
            await asked("both followed", 1, had)
            for _ in range(rng.randint(1, 3)):
                await shelf.change(held, tally)
            await asked("none followed", 6, had)
            if rng.random() < 0.7:
                await asyncio.to_thread(index_follows, root)
                await asked("the index followed", 4, had)
            else:
                await asyncio.to_thread(catalogued, root, await asyncio.to_thread(store_key, root))
                await asked("the catalogue followed", 4, had)
            if rng.random() < 0.4:
                await shelf.change(held, tally)
                await asked("one followed, and a change", 3, had)

    held.run(scenario)
    print(json.dumps({"seed": seed, **tally}))
    assert not found, f"{len(found)} replies are wrong\n" + "\n".join(found[:3])
    assert tally["older"], tally
