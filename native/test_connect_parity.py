"""The owner's reads of ``connect_memory`` through Python and through the built read engine, at one store revision.

Python is the oracle, as in ``test_read_page_parity``, whose vault, frame and engine this file uses. Each call names
what the engine does with it: serve Python's reply byte for byte, or refuse with one reason. Each test runs in both
layouts of a vault.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_connect_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from fastmcp import Client

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_read_page_parity import (  # noqa: E402
    PATIENT,
    SURFACE,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    derived,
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
    init,
    memory_refs,
    read_door_names,
    read_engine_client,
    read_engine_connect_state,
    read_engine_search_state,
    source_corrections,
)
from evermatter import server as server_module  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.vault_store import rederive  # noqa: E402

pytestmark = pytest.mark.timeout(400)


def page_id(at: int) -> str:
    return f"00000000-0000-4000-8000-{at:012d}"


def page(at: int | None, title: str, body: str = "", **front) -> str:
    """The text of a page. `front` goes in as JSON, which YAML reads as it is."""
    fields = {"type": "insight", "title": title, **({} if at is None else {"exomem_id": page_id(at)}), **front}
    header = "".join(f"{name}: {json.dumps(value, ensure_ascii=False)}\n" for name, value in fields.items())
    return f"---\n{header}---\n\n# {title}\n\n{body}\n"


def unplaced(args: dict, served) -> set[str]:
    """The pages that this reply names although the vault lacks them, and that the door cannot tell from a page without a
    record: the target of a call that spells it in another way, and the end of an edge whose place a cut left out."""
    recorded = {record["path"] for record in served.records}
    graph = served.reply.get("graph") or {}
    placed = recorded | {node["path"] for node in graph.get("nodes", ())}
    ends = {edge[end] for edge in graph.get("edges", ()) for end in ("src_key", "dst_key")}
    pages = {key.removeprefix("file:") for key in ends if key.startswith("file:")}
    target = {served.reply["target"]} if "target" in served.reply else set()
    said = {value for value in args.values() if isinstance(value, str)}
    spelled = {path.removesuffix(".md") for path in recorded}
    return (pages - placed) | {name for name in target - said if name.removesuffix(".md") not in spelled}


class Side:
    """A vault with the engine open on it."""

    def __init__(self, root: Path, engine_client, nested: bool) -> None:
        self.root, self.engine, self.nested, self.served = root, engine_client, nested, 0
        self.base = "Knowledge Base/" if nested else ""
        self.notes = f"{self.base}Notes/Insights" if nested else "Insights"

    async def fill(self, pages: dict[str, str]) -> None:
        for rel, text in pages.items():
            await asyncio.to_thread(save, self.root, rel, text)
        for rel in pages:
            await derived(self.root, rel)
        await self.settled()

    async def settled(self) -> None:
        """Wait until the derived rows reflect every page and every overlay, as Python's own replies prove it."""
        def current() -> bool:
            with closing(sqlite3.connect(f"file:{connection.store_path(self.root)}?mode=ro", uri=True)) as store:
                waits = store.execute("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)").fetchone()[0]
                return not waits and rederive.read(store).state == rederive.CURRENT
        async with asyncio.timeout(120):
            while not await asyncio.to_thread(current):
                await asyncio.sleep(0.05)

    def state(self, held: dict) -> dict:
        with capabilities.active_surface(SURFACE):
            return {
                **held,
                "search": read_engine_search_state.search_frame_state(self.root),
                "connect": read_engine_connect_state.connect_frame_state(self.root),
            }

    async def ask(self, args: dict, **frame):
        return await asyncio.to_thread(engine_read, self.engine, self.root, args, "connect", **{"state": self.state, **frame})

    async def oracle(self, args: dict) -> dict:
        def read() -> dict:
            with capabilities.active_surface(SURFACE):
                return commands.op_connect_memory(self.root, **args)
        return json.loads(json.dumps(await asyncio.to_thread(read)))

    async def same(self, **args) -> dict:
        """Python's reply, which the engine gives too, and each page that it names has a record for the door."""
        served, oracle = await self.ask(args), await self.oracle(args)
        same_reply(oracle, served, str(args))
        assert json.dumps(served.reply) == json.dumps(oracle), (args, "every key comes in Python's order")
        lacked = unplaced(args, served)
        assert read_door_names.unrecorded("connect_memory", args, served.reply, served.records) is bool(lacked), (args, lacked)
        self.served += 1
        return oracle

    async def refused(self, reason: str, *, python_fails: bool = False, frame: dict | None = None, **args) -> None:
        served = await self.ask(args, **(frame or {}))
        assert (served.status, served.reason) == ("not_served", reason), (args, served.reply)
        if python_fails:
            with pytest.raises(Exception, match="."):
                await self.oracle(args)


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
            await scenario()
    asyncio.run(within())
    assert side.served, "this test compared nothing"


def change(side, sql: str, *values) -> None:
    """Set a state of the derived rows that only an interrupted pass leaves."""
    with closing(sqlite3.connect(connection.store_path(side.root))) as store, store:
        store.execute(sql, values)


def fail_derivation(side, path: str) -> None:
    """Leave the stored page at `path` as one whose rows the store could not make, and tries to make again much later."""
    change(side, "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, claim, attempts, failed_code, retry_at) "
                 "SELECT path, revision, 'derive', '2026-01-01T00:00:00Z', '', 9, 'derivation_failed', '9999-12-31T00:00:00Z' "
                 "FROM store_pages WHERE path = ?", path)


# --- inbound-links ---------------------------------------------------------------------------


def test_inbound_links_are_pythons_for_each_way_to_name_a_page(side):
    notes, base = side.notes, side.base
    short = notes.removeprefix(base)
    quay, twin = f"{notes}/Quay bell.md", f"{notes}/Old/Quay bell.md"
    pages = {
        quay: page(1, "The bell of the quay"),
        f"{notes}/Lone lamp.md": page(2, "Lamp alone", "Itself: [[Lone lamp]]."),
        f"{notes}/Unread page.md": page(None, "Nobody links here"),
        f"{notes}/zeta.md": page(3, "Zeta", f"[[Lone lamp]] and [[Lone lamp]] on one line.\n\n[[{short}/Lone lamp#Part|the lamp]] "
                                            f"twice [[{short}/Lone lamp]]\n\n" + "word " * 90 + "[[Lone lamp]] " + "tail " * 90),
        f"{notes}/alpha.md": page(4, "Alpha", f"[[{notes}/Quay bell]]\n\n[[Quay bell]] [[Quay bell.md]]\n\n[[Quay bell#Ring]]\n"
                                              "A line\u2028cut [[Lone lamp]]\x0cand cut again"),
        f"{base}Loose folder/loose.md": page(5, "Loose", f"[[{short}/Quay bell]] [[Lone lamp]]"),
    }

    async def scenario():
        await side.fill(pages)
        lamp = await side.same(operation="inbound-links", target=f"{notes}/Lone lamp.md")
        assert lamp["count"] >= 6, "the shapes above are all links"
        for name in (f"{notes}/Lone lamp", f"{short}/Lone lamp.md", "Lone lamp", "Lamp alone", "lamp ALONE", "Lone lamp.md",
                     memory_refs.memory_ref(page_id(2)), f"{notes}/Unread page.md", quay, "Quay bell", "The bell of the quay"):
            for given in ({"target": name}, {"path": name}, {"path": quay, "target": name}):
                await side.same(operation="inbound-links", **given)
        # A second page of the name: the bare name means neither of them.
        one = await side.same(operation="inbound-links", target=quay)
        await side.fill({twin: page(6, "Another bell")})
        two = await side.same(operation="inbound-links", target=quay)
        assert two["count"] < one["count"]
        for name in (twin, "Quay bell", twin.removesuffix(".md")):
            await side.same(operation="inbound-links", target=name)
        for name in ("No such page", f"{notes}/No such page.md", f"{short}/No such page", "Nowhere/at all.md"):
            assert (await side.same(operation="inbound-links", target=name))["inbound"] == []
        if side.nested:
            # A page outside the managed root is no page of the store, so a link from it is left to Python.
            # It still takes the bare name from the lamp, as any page does.
            await side.fill({"Outside/Lone lamp.md": page(7, "Lamp outside")})
            assert (await side.same(operation="inbound-links", target=lamp["target"]))["count"] < lamp["count"]
            await side.fill({"Outside/loose.md": page(8, "Loose", f"[[{notes}/Lone lamp]]")})
            await side.refused("page_unported", operation="inbound-links", target=lamp["target"])

    run(side, scenario)


def test_a_page_keeps_the_links_to_the_paths_that_it_has_left(side):
    notes = side.notes
    left, taken, now = f"{notes}/Left lamp.md", f"{notes}/Taken lamp.md", f"{notes}/New lamp.md"
    pages = {
        now: page(11, "New lamp", moved_from=[{"path": left, "at": "2025-01-01"}, {"path": taken}, now, 7],
                  reclassified_from=f"/{notes}/First lamp.md"),
        taken: page(12, "Taken lamp"),
        f"{notes}/zeta.md": page(13, "Zeta", "[[Left lamp]] [[Left lamp]] [[New lamp]]\n\n[[First lamp]] [[Taken lamp]]"),
        f"{notes}/alpha.md": page(14, "Alpha", f"[[{notes}/Left lamp]] [[{notes}/New lamp]] [[{notes}/Left lamp]]\n\n[[{notes}/First lamp]]"),
    }

    async def scenario():
        await side.fill(pages)
        assert (await side.same(operation="inbound-links", target=now))["count"] == 5
        await side.same(operation="inbound-links", target=taken)
        # The old path stands for the page now, by rules that the port leaves to Python.
        await side.refused("name_unresolved", operation="inbound-links", target=left)
        # A page without an identity owns no links, so the page that left keeps them.
        await side.fill({left: page(None, "Left lamp again")})
        await side.same(operation="inbound-links", target=now)
        await side.fill({left: page(15, "Left lamp again")})
        await side.same(operation="inbound-links", target=now)
        record = read_engine_connect_state.connect_frame_state(side.root)["links"]["relayout"]["path"]
        rows = [{"exomem_id": page_id(12), "old_path": f"{notes}/First lamp.md", "new_path": taken},
                {"exomem_id": None, "old_path": f"{notes}/Gone.md", "new_path": now}]
        await side.fill({record: yaml.safe_dump({"schema_version": 1, "relayouts": {"one": {"rows": rows}}}, sort_keys=False)})
        for target in (taken, now, f"{notes}/zeta.md"):
            await side.same(operation="inbound-links", target=target)

    run(side, scenario)


def entity(at: int, title: str, kind: str = "person", body: str = "", **front) -> str:
    return page(at, title, body, **{"type": "entity", "entity_type": kind, "status": "active", **front})


def test_the_mentions_of_an_entity_come_page_after_page(side):
    notes, folder = side.notes, f"{side.base}Entities/People"
    mira = f"{folder}/Mira Vane.md"
    pages = {
        mira: entity(21, "Mira Vane", aliases=["Mirabel Vane"]),
        f"{folder}/Oskar Lind.md": entity(22, "Oskar Lind", body="With [[Mira Vane]]."),
        **{f"{notes}/{name} slip.md": page(30 + at, f"{name} slip", f"On the quay Mira Vane rang bell {at}.")
           for at, name in enumerate(("Zulu", "Kilo", "Alfa", "Echo", "Mike"))},
        f"{notes}/Linked slip.md": page(40, "Linked slip", "Seen with [[Mira Vane]]."),
    }

    async def scenario():
        await side.fill(pages)
        whole = await side.same(operation="inbound-links", target=mira)
        assert len(whole["derived_mentions"]["mentions"]) == 5, whole
        short = await side.same(operation="inbound-links", target="Entities/People/Mira Vane.md", limit=2)
        seen, after = [], None
        while True:
            given = {} if after is None else {"continuation": after}
            part = await side.same(operation="inbound-links", target=mira, limit=2, **given)
            assert ("inbound" in part) is (after is None)
            seen += [row["path"] for row in part["derived_mentions"]["mentions"]]
            after = part["derived_mentions"].get("continuation")
            if after is None:
                break
        assert len(seen) == 5 and short["derived_mentions"]["continuation"] == seen[1]
        for name in ("Mira Vane", mira.removesuffix(".md"), f"{folder}/Oskar Lind.md"):
            await side.same(operation="inbound-links", target=name)
        await side.same(operation="inbound-links", target=f"{notes}/Zulu slip.md", continuation="x")
        # A walk that has not ended, and one that has failed. The list says so.
        change(side, "INSERT INTO graph_name_mention_pass(name_key, phase, after, attempts) VALUES ('mira vane', 'text', '', 0)")
        assert (await side.same(operation="inbound-links", target=mira))["derived_mentions"]["status"] == "pending"
        change(side, "UPDATE graph_name_mention_pass SET attempts = 2")
        assert (await side.same(operation="inbound-links", target=mira))["derived_mentions"]["status"] == "incomplete"
        await side.same(operation="inbound-links", target=f"{folder}/Oskar Lind.md")

    run(side, scenario)


def silence(side: Side, at: int) -> None:
    """Record that another page replaced this one. The name of the receipt alone decides that."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{page_id(at)}.json").write_text("{}")


def test_a_replaced_source_links_to_nothing_and_mentions_nobody(side):
    sources, mira = f"{side.base}Sources/Articles", f"{side.base}Entities/People/Mira Vane.md"
    pages = {
        mira: entity(61, "Mira Vane"),
        f"{sources}/Old tide.md": page(62, "Old tide", "[[Mira Vane]] sails.", type="source"),
        f"{sources}/New tide.md": page(63, "New tide", "[[Mira Vane]] sails.", type="source"),
        f"{side.notes}/Early slip.md": page(64, "Early slip", "Mira Vane rang."),
        f"{side.notes}/Later slip.md": page(65, "Later slip", "Mira Vane rang."),
    }

    async def scenario():
        await side.fill(pages)
        before = await side.same(operation="inbound-links", target=mira)
        silence(side, 62)
        silence(side, 64)
        after = await side.same(operation="inbound-links", target=mira, limit=1)
        assert (before["count"], after["count"]) == (2, 1)
        assert [len(reply["derived_mentions"]["mentions"]) for reply in (before, after)] == [2, 1]
        assert "continuation" not in after["derived_mentions"]
        silence(side, 61)
        assert (await side.same(operation="inbound-links", target=mira))["derived_mentions"]["mentions"] == []

    run(side, scenario)


# --- resolve-entity --------------------------------------------------------------------------


def test_an_entity_is_found_by_every_spelling_of_its_names(side):
    root = f"{side.base}Entities"
    people, firms = f"{root}/People", f"{root}/Organizations"
    pages = {
        f"{people}/zoe.md": entity(71, "Zo\u00eb Vane", aliases=["Zed", "Stra\u00dfe", 7, "\ufb01nch"]),
        f"{people}/Zoe Vane.md": entity(72, "Zed", aliases="Harbor pilot"),
        f"{people}/Alma.md": entity(73, "Zed", status="ACTIVE", entity_type=" Person "),
        f"{firms}/Zed.md": page(None, "", type="entity", entity_type="organization", status="active"),
        f"{firms}/Quay works.md": entity(74, "\u71c8\u53f0  \u6599\u91d1", "organization", aliases=["\u039b\u03b9\u03bc\u03ac\u03bd\u03b9", "\u041f\u043e\u0440\u0442"]),
        f"{people}/Gone.md": entity(75, "Zed", status="archived"),
        f"{people}/Stateless.md": page(76, "Zed", type="entity", entity_type="person"),
        f"{people}/Untyped.md": entity(77, "Zed", "no such type"),
        f"{people}/A note.md": page(78, "Zed", status="active", entity_type="person"),
        f"{people}/Seven.md": entity(79, 7),
        f"{people}/Below/Zed.md": entity(80, "Zed"),
        f"{side.notes}/Zed.md": entity(81, "Zed"),
    }

    async def scenario():
        await side.fill(pages)
        zed = await side.same(operation="resolve-entity", name="Zed")
        assert (zed["status"], len(zed["candidates"])) == ("ambiguous", 4), zed
        assert [row.get("ref") is None for row in zed["candidates"]].count(True) == 1
        for name in ("zo\u00eb  VANE", "Zoe\u0308 Vane", "STRASSE", "\uff3aed", "FINCH", " harbor\u3000Pilot ", "\u71c8\u53f0 \u6599\u91d1",
                     "\u039b\u0399\u039c\u0386\u039d\u0399", "\u043f\u043e\u0440\u0442", "7", "Nobody here", "Zoe Vane", "  ", "index"):
            for args in ({}, {"entity_type": "person"}, {"entity_family": "organization"}):
                await side.same(operation="resolve-entity", name=name, **args)
        for args in ({"entity_type": "People"}, {"entity_type": "PERSON"}, {"entity_family": "person"}, {"limit": 1}, {"limit": 2},
                     {"limit": 64}, {"entity_type": "organization", "entity_family": "person"}):
            await side.same(operation="resolve-entity", name="Zed", **args)
        # Python passes over a header that is no YAML. The engine does so when the name's letters are not in the page.
        await side.fill({f"{people}/broken.md": "---\ntype: entity\ntitle: [Quill,\n---\n"})
        assert (await side.same(operation="resolve-entity", name="Zed")) == zed
        for name in ("Quill", "7"):
            await side.refused("page_unported", operation="resolve-entity", name=name)
        for args in ({"name": None}, {"name": ""}, {"entity_type": "nonsense"}, {"entity_family": ""}):
            await side.refused("args_unported", python_fails=True, **{"operation": "resolve-entity", "name": "Zed", **args})
        for args in ({"limit": 0}, {"limit": 65}, {"path": f"{people}/zoe.md"}, {"query": "Zed"}):
            await side.refused("args_unported", operation="resolve-entity", name="Zed", **args)
        await side.refused("name_unresolved", operation="resolve-entity", name="\u13a0\u13a1")
        # More entities than one reply holds.
        await side.fill({f"{people}/Many {at:02d}.md": entity(100 + at, "Many") for at in range(18)})
        many = await side.same(operation="resolve-entity", name="many", limit=64)
        assert (len(many["candidates"]), many["omitted_candidate_count"]) == (16, 2)

    run(side, scenario)


#: A type of the vault's own, with a parent, a folder and aliases that no shipped type has.
OVERLAY = yaml.safe_dump({"schema_version": 1, "entity_types": {
    "vessel": {"label": "Vessel", "folder": "Vessels", "parent": "concept", "aliases": ["boats", "sea boat"],
               "capture_guidance": "A boat of the harbor.", "status": "active"},
}}, sort_keys=False)


def test_an_entity_type_of_the_vault_counts_and_a_waiting_page_too(side):
    overlay = f"{side.base}_Schema/entity-types.yaml"
    root = f"{side.base}Entities"
    pages = {
        f"{root}/Vessels/Heron.md": entity(91, "Heron", "Boats"),
        f"{root}/People/Heron.md": entity(92, "Heron", "person"),
    }

    async def scenario():
        await side.fill({overlay: OVERLAY})
        await side.fill(pages)
        both = await side.same(operation="resolve-entity", name="heron")
        assert len(both["candidates"]) == 2, both
        for args in ({"entity_type": "sea-boat"}, {"entity_type": "vessels"}, {"entity_family": "vessel"}, {"entity_family": "concept"}):
            await side.same(operation="resolve-entity", name="heron", **args)
        def other(held: dict) -> dict:
            state = side.state(held)
            for part in ("search", "connect"):
                state[part]["overlays"] = [{**row, "sha256": "0" * 64} for row in state[part]["overlays"]]
            return state
        await side.refused("registry_skew", operation="resolve-entity", name="heron", frame={"state": other})
        # The rows of a saved page may wait: its own text counts at once.
        change(side, "UPDATE store_meta SET value = '0' WHERE key = ?", rederive.OWNER_SCHEMA)
        await side.same(operation="resolve-entity", name="heron")
        change(side, "DELETE FROM store_pages WHERE path = ?", f"{root}/People/Heron.md")
        await side.refused("projection_behind", operation="resolve-entity", name="heron")

    run(side, scenario)


# --- resolve-relation ------------------------------------------------------------------------


def relation(description: str, **more) -> dict:
    return {"parent": "relates_to", "description": description, "direction": "directed", **more}


#: Relations of the vault's own: two that tie, one by an alias, one replaced, one whose words are in another script.
RELATIONS = yaml.safe_dump({"schema_version": 1, "extensions": {
    "vault.moors_at": relation("A boat moors at a quay", aliases=["ties up at", "berths"], inverse="vault.shelters"),
    "vault.shelters": relation("A quay shelters a boat", parent="part_of", inverse="vault.moors_at"),
    "vault.anchors_near": relation("A boat anchors near a quay"),
    "vault.docks": relation("Old word", status="deprecated", replaced_by="vault.moors_at"),
    "vault.lights": relation("\u706f\u53f0\u306e\u5149 \u043c\u0430\u044f\u043a", aliases=["\u039b\u03ac\u03bc\u03c0\u03b5\u03b9"]),
}}, sort_keys=False, allow_unicode=True)


def test_a_relation_is_resolved_by_name_by_alias_and_by_loose_words(side):
    notes = side.notes
    # Outside the section of the relations a label needs its colon, unless the registry has it.
    bullets = "\n".join(("- hoists-----up: [[Quay slip]]", "- Hoists-up: [[Quay slip]]", "* hoists_up: [[Quay slip]]",
                         "- hoists__up: [[Quay slip]]", "- vault.moors_at: [[Quay slip]]", "- berths [[Quay slip]]",
                         "- plainly [[Quay slip]]", "- supports: [[Quay slip]]"))
    section = "## Relations\n\n- warms [[Quay slip]]\n- chills [[Quay slip|the slip]]\n- moors_at [[Quay slip]]\n- core.supports [[Quay slip]]\n"
    pages = {
        f"{notes}/Quay slip.md": page(121, "Quay slip"),
        f"{notes}/Zeta slip.md": page(122, "Zeta slip", f"{bullets}\n\n{section}"),
        f"{notes}/Alfa slip.md": page(123, "Alfa slip", f"{bullets}\n\n## Decision\n\nThe boat stays.\n\n{bullets}\n\n{section}"),
        **{f"{notes}/Warm {at}.md": page(130 + at, f"Warm {at}", section) for at in range(6)},
    }

    async def scenario():
        await side.fill({f"{side.base}_Schema/relation-registry.yaml": RELATIONS})
        await side.fill(pages)
        first = await side.same(operation="resolve-relation", query="a boat at the quay")
        assert first["recurrence_available"] and first["candidates"][0]["evidence"], first
        labels = {row["raw_relation"]: row for row in first["unregistered_pressure"]}
        assert labels["hoists_up"]["count"] >= 6 and len(labels["warms"]["examples"]) == 5, labels
        for name in ("supports", "Supports:", "moors at", "vault.moors_at", "ties-up at", "BERTHS", "vault.docks", "no such label",
                     "core.supports", "part of", "\u039b\u03ac\u03bc\u03c0\u03b5\u03b9", "a :", " "):
            await side.same(operation="resolve-relation", requested_relation=name)
            await side.same(operation="resolve-relation", requested_relation=name, query="quay", path="as given", target="[[X]]")
        for query in ("berths", "BOAT boat, quay.", "\u706f\u53f0\u306e\u6599\u91d1", "\u043c\u0430\u044f\u043a", "\u041c\u0410\u042f\u041a boat\u2122", "nothing alike", "--", "relates_to"):
            await side.same(operation="resolve-relation", query=query)
        # Each list has its own pages.
        for prefix, key in (("extensions", "candidates"), ("observations", "unregistered_pressure")):
            token, seen = f"{prefix}:0", 0
            while token is not None:
                part = await side.same(operation="resolve-relation", query="boat", limit=1, continuation=token)
                seen, token = seen + len(part[key]), part[prefix]["continuation"]
            assert seen == part[prefix]["total"] > 2
            await side.same(operation="resolve-relation", query="boat", continuation=f"{prefix}:99")
        for args in ({"query": None}, {"query": ""}, {"continuation": "extensions"}, {"continuation": "other:1"}, {"continuation": "extensions:-1"},
                     {"continuation": ""}, {"limit": 0}, {"depth": 2}, {"name": "x"}, {"entity_family": "person"}):
            await side.refused("args_unported", python_fails=True, **{"operation": "resolve-relation", "query": "boat", **args})
        for args in ({"registry_scope": "public"}, {"continuation": "extensions: 1"}):
            await side.refused("args_unported", operation="resolve-relation", query="boat", **args)
        # A replaced Source says nothing, so its labels leave the counts.
        silence(side, 122)
        after = await side.same(operation="resolve-relation", query="boat")
        counts = {row["raw_relation"]: row["count"] for row in after["unregistered_pressure"]}
        assert counts["hoists_up"] < labels["hoists_up"]["count"]
        change(side, "UPDATE store_meta SET value = '0' WHERE key = ?", rederive.OWNER_SCHEMA)
        await side.refused("rows_outdated", operation="resolve-relation", query="boat")

    run(side, scenario)


def test_what_the_engine_leaves_to_python(side):
    lamp = f"{side.notes}/Lone lamp.md"

    async def scenario():
        await side.fill({lamp: page(51, "Lone lamp"), f"{side.notes}/alpha.md": page(52, "Alpha", "[[Lone lamp]]")})
        await side.same(operation="inbound-links", target=lamp)
        for args in ({"limit": 0}, {"limit": 65}, {"registry_scope": "public"}, {"relations": [{"kind": "x", "target": "y"}]},
                     {"vocabulary_ref": "x"}):
            await side.refused("args_unported", python_fails=True, operation="inbound-links", **{"target": lamp, **args})
        await side.refused("args_unported", python_fails=True, operation="inbound-links")
        for args in ({"depth": 2}, {"path": 7}, {"nonsense": None}):
            await side.refused("args_unported", operation="inbound-links", **{"target": lamp, **args})
        for operation in ("context", "graph-context", "create-entity", "accept-relation", "nonsense"):
            await side.refused("not_ported", operation=operation, path=lamp)
        def other(caller: dict) -> dict:
            return {**caller, "is_owner": False}
        await side.refused("not_owner", operation="inbound-links", target=lamp, frame={"principal": other})
        def moved(held: dict) -> dict:
            state = side.state(held)
            state["connect"]["overlays"] = [*state["connect"]["overlays"], {"path": "x.yaml", "sha256": None}]
            return state
        await side.refused("registry_skew", operation="inbound-links", target=lamp, frame={"state": moved})
        # Python says beside its reply that the rows of a page are behind.
        fail_derivation(side, lamp)
        assert (await side.oracle({"operation": "inbound-links", "target": lamp}))["notice"]
        await side.refused("derivation_behind", operation="inbound-links", target=lamp)
        await side.refused("derivation_behind", operation="resolve-relation", requested_relation="relates_to")
        change(side, "UPDATE store_meta SET value = '0' WHERE key = ?", rederive.OWNER_SCHEMA)
        await side.refused("rows_outdated", operation="inbound-links", target=lamp)

    run(side, scenario)
