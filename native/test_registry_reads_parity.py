"""The owner's reads of a vocabulary registry (``schema_memory``) through Python and through the built read engine.

Python is the oracle, as in ``test_read_page_parity``, whose vault, frame and engine this file uses. Each call names
what the engine does with it: serve Python's reply byte for byte, or refuse with one reason. Each test runs in both
layouts of a vault.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_registry_reads_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
from fastmcp import Client

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_hunt_Q1 import mounted  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    SURFACE,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    engine_read,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_reply,
    save,
    store_vault,
)

from evermatter import (  # noqa: E402
    capabilities,
    commands,
    epistemic_graph,
    init,
    read_door_names,
    read_engine_client,
    read_engine_registry_reads_state,
    registry_history,
    relation_registry,
    source_corrections,
)
from evermatter import server as server_module  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance import connector_boundary, policy  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402
from evermatter.vault_store import rederive  # noqa: E402
from evermatter.vocabulary import contract, instances, registry, registry_specs  # noqa: E402

pytestmark = pytest.mark.timeout(400)

#: The registries whose adapter decides by itself what `inspect` shows, or adds to it.
BY_ADAPTER = {
    name for name, spec in registry_specs().items()
    if hasattr(spec.adapter, "inspect_view") or hasattr(spec.adapter, "inspect_extra")
}
COUNTED = {name for name, spec in registry_specs().items() if spec.usage is not None}


class Side:
    """A vault with the engine open on it."""

    def __init__(self, root: Path, engine_client, nested: bool) -> None:
        self.root, self.engine, self.nested, self.served = root, engine_client, nested, 0
        self.base = "Knowledge Base/" if nested else ""
        self.notes = f"{self.base}Notes/Insights" if nested else "Insights"

    async def fill(self, pages: dict[str, str]) -> None:
        for rel, text in pages.items():
            await asyncio.to_thread(save, self.root, rel, text)
        await self.settled()

    async def settled(self) -> None:
        """Wait until the derived rows reflect every page and every overlay, and each file holds its page."""
        def current() -> bool:
            with closing(sqlite3.connect(f"file:{connection.store_path(self.root)}?mode=ro", uri=True)) as store:
                waits = store.execute(
                    "SELECT EXISTS(SELECT 1 FROM store_derivation_queue) OR EXISTS(SELECT 1 FROM store_projection_queue)"
                ).fetchone()[0]
                return not waits and rederive.read(store).state == rederive.CURRENT
        async with asyncio.timeout(120):
            while not await asyncio.to_thread(current):
                await asyncio.sleep(0.05)

    def valid(self, subject: str, delta: dict) -> bool:
        with capabilities.active_surface(SURFACE):
            return bool(commands.op_schema_memory(self.root, "propose", subject=subject, proposal=delta)["valid"])

    async def change(self, subject: str, delta: dict, why: str = "The harbour needs it.") -> dict:
        """Save a delta of a registry through the tool's own operation."""
        def write() -> dict:
            with capabilities.active_surface(SURFACE):
                proposed = commands.op_schema_memory(self.root, "propose", subject=subject, proposal=delta)
                assert proposed["valid"], (subject, delta, proposed["findings"])
                given = {"subject": subject, "proposal": delta, "expected_hash": proposed["expected_hash"], "why": why}
                saved = commands.op_schema_memory(self.root, "save", **given)
                # A kind that takes headings over is saved only with the token of its preview.
                if "review_token" in saved:
                    saved = commands.op_schema_memory(self.root, "save", **given, review=saved["review_token"])
                assert saved["saved"], saved
                return saved
        saved = await asyncio.to_thread(store_media.on_store_thread, self.root, write)
        await self.settled()
        return saved

    def state_of(self, subject: str):
        def state(held: dict) -> dict:
            with capabilities.active_surface(SURFACE):
                part = read_engine_registry_reads_state.registry_reads_frame_state(self.root, subject)
            return {**held, "registry_reads": part}
        return state

    async def ask(self, args: dict, **frame):
        frame = {"state": self.state_of(args.get("subject", "contract")), **frame}
        return await asyncio.to_thread(engine_read, self.engine, self.root, args, "registry_reads", **frame)

    async def oracle(self, args: dict) -> dict:
        def read() -> dict:
            with capabilities.active_surface(SURFACE):
                return commands.op_schema_memory(self.root, **args)
        return json.loads(json.dumps(await asyncio.to_thread(read)))

    async def same(self, operation: str, subject: str, **more) -> dict:
        """Python's reply, which the engine gives too."""
        args = {"operation": operation, "subject": subject, **more}
        served, oracle = await self.ask(args), await self.oracle(args)
        same_reply(oracle, served, str(args))
        assert json.dumps(served.reply) == json.dumps(oracle), (args, "every key comes in Python's order")
        assert not read_door_names.unrecorded("schema_memory", args, served.reply, served.records), args
        self.served += 1
        self.records = {record["path"] for record in served.records}
        return oracle

    async def refused(self, reason: str, operation: str, subject: str, *, python_fails: bool = False,
                      frame: dict | None = None, **more) -> None:
        args = {"operation": operation, "subject": subject, **more}
        served = await self.ask(args, **(frame or {}))
        assert (served.status, served.reason) == ("not_served", reason), (args, served.reply)
        if python_fails:
            with pytest.raises(Exception, match="."):
                await self.oracle(args)

    def overlays(self, subject: str) -> set[str]:
        """The page that the vault adds to the registry with, when it has one."""
        path = registry_specs()[subject].overlay(self.root)
        return {path.relative_to(self.root).as_posix()} if path.exists() else set()

    async def pages(self, subject: str, limit: int) -> list[dict]:
        """Every page of `inspect`, each by the continuation of the one before it."""
        found, after = [], None
        while not found or after is not None:
            given = {} if after is None else {"continuation": after}
            found.append(await self.same("inspect", subject, limit=limit, **given))
            after = found[-1]["continuation"]
        return found


@pytest.fixture(params=["nested", "root"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, request.param == "nested")


def run(side: Side, scenario) -> None:
    async def within() -> None:
        async with Client(server_module.build_server(require_auth=False)) as client:
            # The first write through the service makes the index of pending writes, which the engine asks.
            await call(client, "create_note", {"title": "First slip", "type": "insight", "unlinked_reason": "standalone",
                                               "content": "A slip.\n\n## Observations\n- [finding] A first slip"})
            await side.settled()
            await scenario()
    asyncio.run(within())
    assert side.served, "this test compared nothing"


# --- inspect ---------------------------------------------------------------------------------


def labelled(key: str, label: str, changed: str) -> tuple[str, dict, dict]:
    entry = {"description": f"{label} as a kind of word.", "attributes": {"labels": {"en": label}}}
    return key, entry, {"description": changed}


def plain(key: str, label: str, changed: str, **attributes) -> tuple[str, dict, dict]:
    return key, {"label": label, **({"attributes": attributes} if attributes else {})}, {"description": changed}


#: For each registry an entry that a vault adds, and the change of it. The words are out of the order of the alphabet,
#: and one has letters that a frame could write in two ways.
ADDED = {
    "entity-types": ("ferry", {"label": "Ferry", "guidance": "A boat.", "attributes": {"folder": "Ferries"}},
                     {"guidance": "A boat that crosses \u00e9 \u2028 \"water\"."}),
    "relations": ("vault.moors_at", {"description": "Moors at", "parent": "relates_to",
                                     "attributes": {"direction": "directed"}}, {"label": "Lies at", "aliases": ["lies_at"]}),
    "source-kinds": plain("tide-table", "Tide table", "A table of tides."),
    "domains": plain("harbour", "Harbour", "Piers and boats."),
    "document-forms": plain("sketch", "Sketch", "A drawing."),
    "categories": ("mooring", {"description": "Where a boat lies.", "aliases": ["moorings"]},
                   {"description": "Where a boat lies at night."}),
    "kinds": ("mooring", {"description": "Where a boat lies.", "aliases": ["moorings"]},
              {"description": "Where a boat lies at night."}),
    "verdicts": labelled("drifting", "Drifting", "Not yet tied up."),
    "belief-levels": labelled("hazy", "Hazy", "Seen through fog."),
    "modalities": labelled("floats", "Floats", "The unit floats."),
    "inference-modes": labelled("soundings", "Soundings", "Measured with a line."),
    "statuses": plain("moored", "Moored", "Tied up.", **{"class": "live"}),
    "planning-values": plain("kind.voyage", "Voyage", "A trip.", parents=[]),
    "note-types": plain("tide-note", "Tide note", "What the tide did.", role="compiled", folder="Tides"),
    "homes": plain("boats", "Boats", "All the boats.", folder="Boats", topics=["travel"]),
    "measurement-units": plain("cable", "Cable", "A tenth of a sea mile.", symbol="cbl", quantity="length", factor="185.2",
                               offset="0"),
    "sensitivity-classes": plain("berth", "Berth", "Where a boat lies."),
    "relationship-roles": plain("shipmate", "Shipmate", "Sails along."),
}


def test_inspect_is_pythons_for_every_registry_as_it_is_shipped(side):
    async def scenario():
        for subject in sorted(set(registry_specs()) - BY_ADAPTER):
            whole = await side.same("inspect", subject)
            assert "content_hash" in whole, whole
            assert whole["continuation"] is None or whole["returned"] == contract.INSPECT_DEFAULT_LIMIT
            large = await side.same("inspect", subject, limit=contract.INSPECT_MAX_LIMIT)
            assert large["total"] == large["returned"], "no registry is longer than the longest page"
            # One entry to a page, of the shorter ones, and three of the others.
            limit = 1 if large["total"] < 8 else 7
            seen = [row for page in await side.pages(subject, limit) for row in page["entries"]]
            assert seen == large["entries"], subject
            assert (large["counts"] == "available") is (subject in COUNTED), subject
            if subject not in COUNTED:
                # A new vault has one overlay of its own.
                assert side.records == side.overlays(subject), "shipped entries come from no page"

    run(side, scenario)


@pytest.mark.parametrize("subjects", [sorted(COUNTED & set(ADDED)), sorted(set(ADDED) - COUNTED)], ids=["counted", "uncounted"])
def test_inspect_is_pythons_after_an_entry_is_added_changed_and_retired(side, subjects):
    async def scenario():
        for subject in subjects:
            key, entry, change = ADDED[subject]
            before = await side.same("inspect", subject, limit=1)
            await side.change(subject, {"upsert": {key: entry}})
            added = await side.same("inspect", subject, limit=200)
            assert key in [row["key"] for row in added["entries"]], subject
            assert side.records >= side.overlays(subject) != set()
            if before["continuation"]:
                # The registry is another one now, which Python names as an error.
                await side.refused("args_unported", "inspect", subject, python_fails=True, continuation=before["continuation"])
            await side.change(subject, {"upsert": {key: change}})
            changed = await side.same("inspect", subject, limit=200)
            assert changed["entries"] != added["entries"], subject
            others = [row["key"] for row in changed["entries"] if row["status"] == "active" and row["key"] != key]
            # Not every registry takes a shipped entry for a replacement, or lets an entry go without one.
            ways = [*({"deprecate": {key: other}} for other in (None, *others)), {"remove": [key]}]
            await side.change(subject, next(delta for delta in ways if side.valid(subject, delta)))
            retired = await side.same("inspect", subject, limit=200)
            assert {row["key"]: row["status"] for row in retired["entries"]}.get(key) != "active", subject
            await side.pages(subject, 9)

    run(side, scenario)


# --- the counts ------------------------------------------------------------------------------


def page_id(at: int) -> str:
    return f"00000000-0000-4000-8000-{at:012d}"


def page(at: int | None, title: str, body: str = "", **front) -> str:
    """The text of a page. `front` goes in as JSON, which YAML reads as it is."""
    fields = {"type": "insight", "title": title, **({} if at is None else {"exomem_id": page_id(at)}), **front}
    header = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in fields.items())
    return f"---\n{header}---\n\n# {title}\n\n{body}\n"


def counts(reply: dict) -> dict[str, int]:
    """The entries that are in use, and how often."""
    assert reply["counts"] == "available", reply
    return {row["key"]: row["count"] for row in reply["entries"] if row["count"]}


async def counted(side: Side, subject: str) -> dict[str, int]:
    """The counts of the whole registry. Each page by continuation has the same ones in the same order."""
    whole = await side.same("inspect", subject, limit=200)
    parts = await side.pages(subject, max(1, whole["total"] // 3))
    assert [row for part in parts for row in part["entries"]] == whole["entries"]
    order = [(row["status"] != "active", -row["count"], row["key"]) for row in whole["entries"]]
    assert order == sorted(order)
    return counts(whole)


def test_entity_types_and_note_types_are_counted_by_page(side):
    people, sites = f"{side.base}Entities/People", f"{side.base}Entities/Ferries"
    def entity(at: int, title: str, kind, **front) -> str:
        return page(at, title, **{"type": "entity", "status": "active", "entity_type": kind, **front})

    async def scenario():
        await side.change("entity-types", {"upsert": {"ferry": {**ADDED["entity-types"][1], "aliases": ["paddle boat"]}}})
        await side.fill({
            f"{people}/zoe.md": entity(1, "Zoe Vane", "person"),
            f"{people}/Abel.md": entity(2, "Abel Lind", " Humans "),
            f"{people}/Mira.md": entity(3, "Mira Vane", "PEOPLE"),
            f"{people}/Kiln.md": entity(4, "Kiln", "\u212aing"),
            f"{people}/Nobody.md": entity(5, "Nobody", "no such type"),
            f"{people}/Number.md": entity(6, "Number", 7),
            f"{people}/Empty.md": entity(7, "Empty", ""),
            f"{people}/Typeless.md": page(8, "Typeless", type="entity"),
            f"{sites}/Swan.md": entity(9, "The Swan", "Paddle-Boat"),
            f"{sites}/Teal.md": entity(10, "The Teal", "Ferries"),
            f"{side.notes}/Slip.md": page(11, "A slip", entity_type="person"),
            f"{side.notes}/Odd.md": page(12, "An odd slip", type="no such type"),
            f"{side.notes}/Bare.md": "No header here.\n",
            f"{side.notes}/Void.md": "",
            f"{side.notes}/Head.md": "---\ntype: insight\ntitle: Head\n---",
        })
        held = await counted(side, "entity-types")
        assert held["person"] >= 3 and held["ferry"] == 2, held
        assert {f"{people}/zoe.md", f"{sites}/Swan.md"} <= side.records
        assert not {f"{people}/Nobody.md", f"{side.notes}/Slip.md"} & side.records
        held = await counted(side, "note-types")
        assert held["insight"] >= 3 and held["entity"] >= 9, held
        assert f"{side.notes}/Head.md" in side.records and f"{side.notes}/Odd.md" not in side.records
        # A page of a shipped type that the registry then retires counts under it, below the active ones.
        await side.change("entity-types", {"deprecate": {"ferry": None}})
        await counted(side, "entity-types")

    run(side, scenario)


def silence(side: Side, at: int) -> None:
    """Record that another page replaced this one. The name of the receipt alone decides that."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{page_id(at)}.json").write_text("{}")


def test_relations_are_counted_by_what_an_author_wrote(side):
    notes = side.notes
    names = ("Quay", "Pier", "Lamp")

    async def scenario():
        await side.change("relations", {"upsert": {"vault.moors_at": {**ADDED["relations"][1], "aliases": ["moors_at", "lies_at"]}}})
        await side.fill({f"{notes}/{name}.md": page(20 + at, name) for at, name in enumerate(names)})
        await side.fill({
            f"{notes}/Zulu.md": page(30, "Zulu", "## Relations\n\n- supports [[Quay]]\n- supports [[Quay]]\n- moors_at [[Pier]]\n"
                                                 "- lies_at [[Lamp]]\n- nowhere [[Lamp]]\n- [[Pier]]\n"),
            f"{notes}/Alfa.md": page(31, "Alfa", "## Relations\n\n- vault.moors_at [[Quay]]\n- contradicts [[Pier]]\n\n"
                                                 "- supports [[Quay]] [[Pier]]\n- \u0441\u0432\u044f\u0437\u0430\u043d [[Quay]]\n\nA plain [[Lamp]].",
                                     related=["[[Quay]]"], supersedes="[[Lamp]]"),
        })
        held = await counted(side, "relations")
        assert held["supports"] >= 2 and held["vault.moors_at"] == 3 and held["contradicts"] == 1, held
        assert {f"{notes}/Zulu.md", f"{notes}/Alfa.md"} <= side.records
        assert not {f"{notes}/{name}.md" for name in names} & side.records, "a relation counts on the page that has it"
        # Python counts the relations of a replaced page too.
        silence(side, 31)
        assert await counted(side, "relations") == held
        # An older parser kept other spellings of a label, which Python reads by their normal form.
        prefix = relation_registry.CORE_PREFIX
        spelled = (" Moors - AT :", "Moors - AT:", f"{prefix}supports", "Supports::", f"{prefix}nowhere", "-moors_at", "", "\u017fupports",
                   "\u0441\u0432\u044f\u0437\u0430\u043d", "vault.moors_at\u00a0")
        for at, label in enumerate(spelled):
            change(side, "INSERT INTO graph_edges SELECT " + ", ".join(
                {"edge_key": f"'extra {at}'", "relation_type": "NULL", "raw_relation": "?", "registry_status": "'candidate'"}.get(name, name)
                for name in columns(side, "graph_edges")) + " FROM graph_edges WHERE origin = 'markdown_relation' LIMIT 1", label)
        more = await counted(side, "relations")
        assert (more["supports"], more["vault.moors_at"]) == (held["supports"] + 2, held["vault.moors_at"] + 2), more

    run(side, scenario)


def test_categories_are_counted_once_for_each_unit(side):
    async def scenario():
        await side.change("categories", {"upsert": {"mooring": ADDED["categories"][1], "berth": {"description": "A place."}}})
        await side.fill({
            f"{side.notes}/Zulu.md": page(40, "Zulu", "- [mooring] The Swan lies here ^swan\n- [Moorings, decision] The Teal too\n"
                                                      "- [berth, mooring] Two of them\n- [mooring, moorings] One of them\n"
                                                      "- [nowhere] A word of its own\n- [decisions] It is so"),
            f"{side.notes}/Alfa.md": page(41, "Alfa", "- [berth, nowhere] A place\n- [\u0133zer] Iron"),
        })
        held = await counted(side, "categories")
        assert (held["mooring"], held["berth"]) == (4, 2) and held["decision"] >= 2, held
        assert {f"{side.notes}/Zulu.md", f"{side.notes}/Alfa.md"} <= side.records
        # Two categories of a unit become one, which counts it once.
        await side.change("categories", {"deprecate": {"berth": "mooring"}})
        await counted(side, "categories")
        await side.change("categories", {"remove": ["berth"]} if side.valid("categories", {"remove": ["berth"]})
                          else {"upsert": {"berth": {"description": "No place."}}})
        await counted(side, "categories")
        # A vault from before units could have more than one category.
        change(side, "ALTER TABLE graph_unit_categories RENAME TO kept_away")
        try:
            served = await side.ask({"operation": "inspect", "subject": "categories"})
            assert served.status == "served"
        finally:
            change(side, "ALTER TABLE kept_away RENAME TO graph_unit_categories")

    run(side, scenario)


def test_an_entry_that_names_a_skill_is_left_to_python(side):
    async def scenario():
        whole = await side.same("inspect", "categories", limit=200)
        def named(held: dict) -> dict:
            state = side.state_of("categories")(held)
            for row in state["registry_reads"]["registry"]["listed"]["entries"]:
                if row["key"] == whole["entries"][3]["key"]:
                    row["row"] = None
            return state
        await side.refused("page_unported", "inspect", "categories", frame={"state": named})
        served = await side.ask({"operation": "inspect", "subject": "categories", "limit": 3}, state=named)
        assert served.status == "served"
        spec = registry_specs()["categories"]
        snapshot = registry.load(spec, side.root)
        entry = next(iter(snapshot.entries.values()))
        skilled = dataclasses.replace(entry, attributes={"skill": "tide-tables"})
        rows = read_engine_registry_reads_state._rows(  # noqa: SLF001
            spec, dataclasses.replace(snapshot, entries={entry.key: skilled}))
        assert rows == [{"key": entry.key, "active": True, "row": None}]

    run(side, scenario)


def test_source_kinds_and_domains_are_counted_in_the_catalogue(side):
    sources = f"{side.base}Sources/Articles"

    async def scenario():
        await side.change("source-kinds", {"upsert": {"tide-table": {"label": "Tide table", "aliases": ["tide-tables"]}}})
        await side.change("domains", {"upsert": {"harbour": {"label": "Harbour", "aliases": ["harbours"]}}})
        def source(at: int, title: str, kind: str, domain: str) -> str:
            return page(at, title, type="source", source_kind=kind, source_type=kind, domain=domain)
        await side.fill({
            f"{sources}/Zulu.md": source(50, "Zulu", "tide-table", "harbour"),
            f"{sources}/Alfa.md": source(51, "Alfa", "tide-tables", "harbours"),
            f"{sources}/Kilo.md": source(52, "Kilo", "article", "travel"),
            f"{sources}/Mike.md": source(53, "Mike", "no such kind", "no such domain"),
            **({"Outside/Echo.md": source(54, "Echo", "tide-table", "harbour")} if side.nested else {}),
        })
        kinds, domains = await counted(side, "source-kinds"), await counted(side, "domains")
        assert kinds["tide-table"] >= 1 and domains["harbour"] >= 1, (kinds, domains)
        assert f"{sources}/Zulu.md" in side.records and "Outside/Echo.md" not in side.records
        silence(side, 50)
        assert await counted(side, "source-kinds") == kinds
        # A page that counts and that the store does not hold: the door could not ask for its release.
        await side.same("inspect", "note-types")
        change(side, "UPDATE graph_nodes SET path = 'Elsewhere/Kilo.md' WHERE kind = 'file' AND path = ?", f"{sources}/Kilo.md")
        await side.refused("page_unported", "inspect", "note-types")

    run(side, scenario)


def test_homes_are_counted_by_folder(side):
    async def scenario():
        for key, folder, topic in (("boats", "Boats", "travel"), ("lamps", "Lamps", "business"), ("empty", "Nothing", "food")):
            await side.change("homes", {"upsert": {key: {"label": key.title(), "attributes": {"folder": folder, "topics": [topic]}}}})
        base = f"{side.base}Notes/"
        await side.fill({
            f"{base}Boats/Zulu.md": page(60, "Zulu"), f"{base}Boats/Deep/Alfa.md": page(61, "Alfa"),
            f"{base}Boatsheds/Kilo.md": page(62, "Kilo"), f"{base}Lamps/\u00c9t\u00e9.md": page(63, "Ete"),
        })
        whole = await side.same("inspect", "homes", limit=200)
        assert counts(whole) == {"boats": 2, "lamps": 1}, whole
        assert whole["entries"][-1]["count"] == 0
        assert {f"{base}Boats/Zulu.md", f"{base}Lamps/\u00c9t\u00e9.md"} <= side.records
        assert f"{base}Boatsheds/Kilo.md" not in side.records

    run(side, scenario)


def change(side, sql: str, *values) -> None:
    """Set a state of the derived rows that only an interrupted pass leaves."""
    with closing(sqlite3.connect(connection.store_path(side.root))) as store, store:
        store.execute(sql, values)


def test_counts_over_rows_that_are_behind_are_left_to_python(side, monkeypatch):
    slip = f"{side.notes}/Zulu.md"
    # One registry that is counted in the graph, one in the catalogue.
    subjects = ("note-types", "domains")

    async def scenario():
        await side.fill({slip: page(70, "Zulu")})
        for subject in subjects:
            await side.same("inspect", subject)
        queue = ("INSERT INTO store_derivation_queue(path, revision, operation, queued_at, claim, attempts, failed_code, retry_at) "
                 "SELECT path, revision, 'derive', '2026-01-01T00:00:00Z', '', 9, ?, '9999-12-31T00:00:00Z' "
                 "FROM store_pages WHERE path = ?")
        # A page that waits is an unknown count, never a zero. One that failed counts by its old rows.
        for failed in (None, "derivation_failed"):
            change(side, queue, failed, slip)
            for subject in subjects:
                await side.refused("derivation_behind", "inspect", subject)
            await side.same("inspect", "statuses")
            change(side, "DELETE FROM store_derivation_queue")
        for key, moved, reason in (
            (rederive.REGISTRY_REVISION, "-1", "registry_behind"), (rederive.OWNER_SCHEMA, "1", "rows_outdated"),
            (rederive.ADMISSION_VERSION, "0", "rows_outdated"), (rederive.PARSER_VERSION, "1", "rows_outdated"),
        ):
            with closing(sqlite3.connect(connection.store_path(side.root))) as store:
                (value,) = store.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
            change(side, "UPDATE store_meta SET value = ? WHERE key = ?", moved, key)
            for subject in subjects:
                await side.refused(reason, "inspect", subject)
            change(side, "UPDATE store_meta SET value = ? WHERE key = ?", value, key)
        for subject in subjects:
            await side.same("inspect", subject)
        monkeypatch.setattr(epistemic_graph, "graph_enabled", lambda: False)
        assert (await side.oracle({"operation": "inspect", "subject": "note-types"}))["reason"] == "graph_disabled"
        await side.refused("surface", "inspect", "note-types")
        await side.same("inspect", "domains")

    run(side, scenario)


def test_a_policy_that_comes_while_the_pages_are_counted_ends_the_read(side):
    folder = policy.governance_root(side.root)

    async def scenario():
        await side.same("inspect", "note-types")
        # So many nodes that the count takes longer than the policy needs to come.
        change(side, "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 150000) "
                     "INSERT INTO graph_nodes SELECT 'extra ' || i, " + ", ".join(
                         "'elsewhere'" if name == "page_type" else name for name in columns(side, "graph_nodes")[1:])
                     + " FROM n, (SELECT * FROM graph_nodes WHERE kind = 'file' LIMIT 1)")
        args = {"operation": "inspect", "subject": "note-types"}
        took = float("inf")
        for _ in range(3):  # the first call reads the pages of the store from the disk
            started = time.monotonic()
            assert (await side.ask(args)).status == "served"
            took = min(took, time.monotonic() - started)
        folder.mkdir(parents=True, exist_ok=True)
        rule = folder / "policy.yaml"
        def arrive() -> None:
            rule.write_text("schema_version: 1\n")
        reasons = []
        # A busy machine is now slower and now faster than it was, so the policy comes a little earlier each time until it meets the count.
        while len(reasons) < 12 and ("not_served", "governance") not in reasons:
            part = 0.9 - 0.05 * len(reasons)
            begun = asyncio.create_task(side.ask(args))
            await asyncio.sleep(took * part)
            # The state said that there is no policy, and the engine had begun.
            arrive()
            served = await begun
            reasons.append((served.status, served.reason))
            rule.unlink()
        assert ("not_served", "governance") in reasons, reasons

    run(side, scenario)


def columns(side: Side, table: str) -> list[str]:
    with closing(sqlite3.connect(connection.store_path(side.root))) as store:
        return [row[1] for row in store.execute(f"PRAGMA table_info({table})")]


# --- history ---------------------------------------------------------------------------------


def test_history_is_pythons_for_no_version_one_and_several(side):
    async def scenario():
        for subject in sorted(registry_specs()):
            assert (await side.same("history", subject))["versions"] == []
            assert side.records == side.overlays(subject)
        key, entry, change = ADDED["statuses"]
        await side.change("statuses", {"upsert": {key: entry}}, why="  The harbour  \u00e9 \u2028 \"needs\" it. ")
        (one,) = (await side.same("history", "statuses"))["versions"]
        assert one["added"] and one["why"] and one["principal"]
        assert one["path"] in side.records
        # Two subjects have one overlay, and so one history.
        await side.change("domains", {"upsert": {"harbour": {"label": "Harbour"}}})
        assert len((await side.same("history", "source-kinds"))["versions"]) == 1
        await side.change("statuses", {"upsert": {key: change}})
        await side.change("statuses", {"deprecate": {key: "active"}})
        several = (await side.same("history", "statuses"))["versions"]
        assert len(several) == 3 and [row["version"] for row in several] == sorted((row["version"] for row in several), reverse=True)
        assert {row["path"] for row in several} < side.records
        await side.same("inspect", "statuses")

    run(side, scenario)


def test_the_headers_of_the_versions_are_read_as_python_reads_them(side):
    folder = registry_history.history_dir(side.root, "statuses")
    mark = registry_history._HEADER_PREFIX  # noqa: SLF001
    kept = [
        f'{mark}{{"after":"abcd","at":"x","before":"","operation":"save","why":0}}\nschema_version: 1\n',
        f'{mark}{{"added":{{"zulu":["b","a"],"alfa":"no list"}},"at":[1,{{"b":1.5,"a":null}}],"principal":true}}\n',
        f"{mark}not JSON\nschema_version: 1\n",
        f'{mark}{{"at":"cut\nschema_version: 1\n',
        f"{mark}[1,2]\n",
        "schema_version: 1\n",
        f"{mark}{{}}",
        "",
    ]

    def name(at: int) -> str:
        return f"20260102T0304050000{at:02d}Z-0123abc{at % 10}"

    async def scenario():
        relative = folder.relative_to(side.root).as_posix()
        for at, text in enumerate(kept):
            await asyncio.to_thread(save, side.root, f"{relative}/{name(at)}.yaml", text)
        await side.settled()
        held = (await side.same("history", "statuses"))["versions"]
        assert len(held) == len(kept)
        assert held[-1]["why"] is None and held[-1]["before_hash"] == "0123abc0"
        # What a synchroniser leaves beside a version is none.
        for other in (f"{name(1)} (1).yaml", f"{name(1)}.sync-conflict.yaml", f"{name(1)}.yml", "note.yaml", f"{name(1).upper()}.yaml"):
            (folder / other).write_text(kept[0])
        (folder / "more").mkdir()
        assert (await side.same("history", "statuses"))["versions"] == held
        # Python shows the newest twenty.
        for at in range(len(kept), 24):
            await asyncio.to_thread(save, side.root, f"{relative}/{name(at)}.yaml", kept[0])
        await side.settled()
        assert len((await side.same("history", "statuses"))["versions"]) == registry_history.HISTORY_KEEP
        # Headers that Python may read, and that it did not write.
        newest = folder / f"{name(23)}.yaml"
        before = newest.read_bytes()
        for doubtful in ('{"at": "x"}', '{"at":NaN}', '{"at":1,"at":2}', '{"added":{"a":[1]}}', '{"at":123456789012345678901234567890}'):
            newest.write_text(f"{mark}{doubtful}\n")
            await side.refused("page_unported", "history", "statuses")
        newest.write_bytes(b"\xff" + before)
        assert len((await side.same("history", "statuses"))["versions"]) == registry_history.HISTORY_KEEP - 1
        newest.write_bytes(before)
        # The store does not hold this version, so the door could not ask for its release.
        (folder / f"{name(30)}.yaml").write_text(kept[0])
        await side.refused("page_unported", "history", "statuses")

    run(side, scenario)


def test_a_link_on_the_way_to_a_version_is_left_to_python(side):
    folder = registry_history.history_dir(side.root, "statuses")

    async def scenario():
        await side.change("statuses", {"upsert": {ADDED["statuses"][0]: ADDED["statuses"][1]}})
        (one,) = (await side.same("history", "statuses"))["versions"]
        version = side.root / one["path"]
        second = side.root.parent / "second.yaml"
        os.link(version, second)
        await side.refused("vault_layout", "history", "statuses")
        second.unlink()
        await side.same("history", "statuses")
        version.rename(second)
        version.symlink_to(second)
        await side.refused("vault_layout", "history", "statuses")
        version.unlink()
        version.mkdir()
        await side.refused("vault_layout", "history", "statuses")
        version.rmdir()
        second.rename(version)
        away = side.root.parent / "away"
        folder.rename(away)
        assert (await side.same("history", "statuses"))["versions"] == []
        folder.symlink_to(away)
        await side.refused("vault_layout", "history", "statuses")
        folder.unlink()
        folder.write_text("no folder")
        await side.refused("vault_layout", "history", "statuses")
        folder.unlink()
        away.rename(folder)
        await side.same("history", "statuses")

    run(side, scenario)


def test_a_mount_on_the_way_to_a_version_is_left_to_python(side, request):
    """A folder that is mounted at a second place keeps its device number."""
    if not mounted(request):
        side.served += 1
        return
    folder = registry_history.history_dir(side.root, "statuses")

    async def scenario():
        await side.change("statuses", {"upsert": {ADDED["statuses"][0]: ADDED["statuses"][1]}})
        await side.same("history", "statuses")
        (folder / "more").mkdir()
        for place in (folder, folder / "more"):
            subprocess.run(["mount", "--bind", folder, place], check=True)
            try:
                await side.refused("vault_layout", "history", "statuses")
            finally:
                subprocess.run(["umount", "-l", place], check=True)
        await side.same("history", "statuses")

    run(side, scenario)


# --- what stays with Python ------------------------------------------------------------------


def test_an_entry_that_no_json_text_holds_is_left_to_python(side):
    """A registry whose rows hold a date is shown by the page that does not have it."""
    async def scenario():
        await side.same("inspect", "sync-providers", limit=3)
        def dated(held: dict) -> dict:
            state = side.state_of("sync-providers")(held)
            state["registry_reads"]["registry"]["listed"]["entries"][5]["row"] = None
            return state
        frame = {"state": dated}
        served = await side.ask({"operation": "inspect", "subject": "sync-providers", "limit": 5}, **frame)
        assert (served.status, served.reply["returned"]) == ("served", 5)
        await side.refused("page_unported", "inspect", "sync-providers", limit=6, frame=frame)
        for value in ({"day": datetime.date(2026, 1, 2)}, [float("nan")], "\ud800"):
            assert read_engine_registry_reads_state._written(value) is None  # noqa: SLF001

    run(side, scenario)


def test_what_the_engine_leaves_to_python(side, monkeypatch):
    subject = "statuses"

    async def scenario():
        first = await side.same("inspect", subject, limit=2)
        await side.same("inspect", subject, limit=20)
        after = first["continuation"]
        for more in ({"limit": 0}, {"limit": 201}, {"continuation": "x"}, {"continuation": after + ":0123456789abcdef"},
                     {"continuation": "v1:0123456789abcdef:2"}, {"why": "x"}, {"proposal": {"upsert": {}}},
                     {"target": "x"}, {"version": "x"}):
            await side.refused("args_unported", "inspect", subject, python_fails=True, **more)
        for more in ({"registry_scope": "public"}, {"strict": True}, {"save": True}, {"limit": True}, {"limit": 2.0},
                     {"context": {"domain": "travel"}}, {"nonsense": None}):
            await side.refused("args_unported", "inspect", subject, **more)
        added = {"upsert": {ADDED[subject][0]: ADDED[subject][1]}}
        await side.refused("not_ported", "propose", subject, proposal=added)
        await side.refused("not_ported", "save", subject, proposal=added, expected_hash="none", why="x")
        for operation in ("restore", "nonsense", " inspect", "Inspect"):
            await side.refused("not_ported", operation, subject)
        await side.refused("not_ported", "census", "relations")
        await side.refused("not_ported", "inspect", "contract")
        await side.refused("not_ported", "inspect", "Statuses")
        for name in sorted(BY_ADAPTER):
            await side.refused("not_ported", "inspect", name)
        def other(caller: dict) -> dict:
            return {**caller, "is_owner": False}
        for operation in ("inspect", "history"):
            await side.refused("not_owner", operation, subject, frame={"principal": other})
        for more in ({"limit": 3}, {"continuation": after}, {"version": "x"}, {"why": "x"}):
            await side.refused("args_unported", "history", subject, python_fails=True, **more)
        await side.refused("args_unported", "history", subject, registry_scope="public")

        # A save after the worker made the state, and one before the engine opened its window.
        old = await asyncio.to_thread(side.state_of(subject), {})
        await side.change(subject, added)
        def before(held: dict) -> dict:
            return {**held, **old}
        for operation in ("inspect", "history"):
            await side.refused("registry_skew", operation, subject, frame={"state": before})
        await side.same("inspect", subject)
        stray = side.root / registry_specs()["sync-providers"].overlay(side.root).relative_to(side.root)
        stray.write_text("schema_version: 1\n")
        await side.refused("registry_skew", "inspect", "sync-providers")
        stray.unlink()
        await side.same("inspect", "sync-providers")

        # The registries of the vault are bound to instances.
        with monkeypatch.context() as patched:
            patched.setattr(instances, "configuration", lambda root: {"public": None, "private": {}})
            patched.setattr(instances, "select", lambda root, spec, *more, **kept: spec)
            await side.refused("registry_skew", "inspect", subject)
        bound = side.root / connector_boundary.requirement_relative_path()
        def unbound(held: dict) -> dict:
            state = side.state_of(subject)(held)
            bound.write_text("{}")
            return state
        await side.refused("registry_skew", "inspect", subject, frame={"state": unbound})
        bound.unlink()

        # A policy that comes after the state.
        folder = policy.governance_root(side.root)
        folder.mkdir(parents=True, exist_ok=True)
        rule = folder / "policy.yaml"
        def ruled(held: dict) -> dict:
            state = {**side.state_of(subject)(held)}
            rule.write_text("schema_version: 1\n")
            return state
        await side.refused("governance", "inspect", subject, frame={"state": ruled})
        rule.unlink()
        await side.same("inspect", subject)

    run(side, scenario)
