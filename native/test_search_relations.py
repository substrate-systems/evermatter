"""Compare the searches that ask for a relation with Python's.

``search_memory`` with ``options.relations`` returns the pages that stand in a named relation to another page, and says
of each hit which relation qualifies it. Python is the oracle, as in ``test_search_hunt``, whose two sides this file uses.
The vaults are drawn from a fixed seed: their pages write shipped relations and the vault's own in every form that a page
can, and the vault's registry has kinds of a shipped relation, other spellings, and relations that others replaced.
"""

from __future__ import annotations

import asyncio
import json
import random
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from test_cited_by_parity import index  # noqa: E402
from test_query_records_parity import published  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
)
from test_search_hunt import difference, side  # noqa: E402, F401
from test_search_parity import (  # noqa: E402
    CARGO,
    SIGHTINGS,
    call,
    engine_search,
    file_page,
    linked,
    same_deep_search,
    serving,
    settled,
)
from test_vector_search_parity import (  # noqa: E402
    compared,
    embedded,
    install_encoder,
    install_picture_encoder,
    warmed,
)

from evermatter import (  # noqa: E402
    clip_index,
    clip_query,
    extraction_parts,
    memory_refs,
    read_engine_search_state,
    readiness,
    vault,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.vault_store import rederive, relationships  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_search_hunt`: the shared fixtures, held by the module.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

BASE = "Knowledge Base"
NOTES = f"{BASE}/Notes/Insights"
REGISTRY = f"{BASE}/_Schema/relation-registry.yaml"
EXTENSIONS = {
    "harbor.shelters": {"parent": "supports", "description": "Keeps the weather off", "aliases": ["guards"]},
    "harbor.flanks": {"parent": "links_to", "description": "Lies beside", "direction": "symmetric"},
    "harbor.moors_to": {"parent": "depends_on", "description": "Is tied up at"},
    "harbor.berths_at": {"parent": "supports", "description": "Lay at", "status": "deprecated", "replaced_by": "harbor.moors_to"},
    "harbor.lay_by": {"parent": "relates_to", "description": "Lay by", "status": "deprecated", "replaced_by": "harbor.berths_at"},
}
OVERLAY = json.dumps({"schema_version": 1, "extensions": EXTENSIONS})


def note(title: str, body: str, **front) -> str:
    fields = {"type": "insight", "title": title, "updated": "2025-02-04", **front}
    return "".join(["---\n", *(f"{key}: {json.dumps(value)}\n" for key, value in fields.items()), "---\n\n", f"# {title}\n\n{body}\n"])


def unmatched(served, oracle: dict, logged: dict) -> str:
    """How the two sides differ, or which page at the other end of a relation the door would not hear of."""
    found = difference(served, oracle, logged)
    known = {record["path"] for record in served.records or ()}
    named = {hit["relation_match"]["counterpart"] for hit in oracle["hits"] if "relation_match" in hit}
    return found or "".join(f"no record of {path}\n" for path in sorted(named - known))


def matches(reply: dict) -> dict[str, dict]:
    return {hit["title"]: hit["relation_match"] for hit in reply["hits"]}


# --- One vault by hand -------------------------------------------------------------------------

#: The page that writes the relations: under a heading of their own, in a unit that has ended, and in one that has not.
QUAY = f"""The harbor quay.

## Relations

- supports [[{NOTES}/Shed]]
- contradicts [[{NOTES}/Crane]]
- guards [[{NOTES}/Barrel]]
- harbor.berths_at [[{NOTES}/Winch]]
- core.refines [[{NOTES}/Lamp]]
- nonsense [[{NOTES}/Shed]]

## Ties

- blocks: [[{NOTES}/Loose]]

## Decision
- id: rope
- as_of: 2021-01-01
- as_of_precision: year
- until: 2024-03-01
- relations: depends_on: [[{NOTES}/Rope]]

The harbor rope is new.

## Open question
- id: sail
- until: 2999-03-01
- relations: depends_on: [[{NOTES}/Sail]]

Does the harbor sail hold?
"""
BY_HAND = {f"{NOTES}/{name}.md": note(name, f"The harbor {name.lower()}.") for name in
           ("Shed", "Crane", "Barrel", "Winch", "Lamp", "Rope", "Sail", "Loose")} | {f"{NOTES}/Quay.md": note("Quay", QUAY)}


def test_a_search_keeps_the_pages_that_stand_in_the_named_relation(side):  # noqa: F811
    """Catches an engine that answers with the pages of another relation, of the other direction, or with none that a kind
    of the relation or its predecessor brings; and one that shows an ended relation as one that holds."""
    expected = [
        # A kind of the named relation counts too, and so does the one that it replaced.
        ({"relations": ["supports"]}, {"Quay": "outbound", "Shed": "inbound", "Barrel": "inbound", "Winch": "inbound"}),
        ({"relations": ["supports"], "relation_direction": "outbound"}, {"Quay": "outbound"}),
        ({"relations": ["Supports:"], "relation_direction": "inbound"}, {"Shed": "inbound", "Barrel": "inbound", "Winch": "inbound"}),
        # Both ends of a symmetric relation say the same.
        ({"relations": ["contradicts"], "relation_direction": "inbound"}, {"Crane": "inbound", "Quay": "outbound"}),
        ({"relations": ["guards"], "relation_direction": "any"}, {"Quay": "outbound", "Barrel": "inbound"}),
        ({"relations": ["harbor.moors_to"]}, {"Quay": "outbound", "Winch": "inbound"}),
        ({"relations": ["core.refines", "refines"]}, {"Quay": "outbound", "Lamp": "inbound"}),
        ({"relations": ["depends_on"]}, {"Quay": "outbound", "Rope": "inbound", "Sail": "inbound"}),
        ({"relations": ["blocks"]}, {"Quay": "outbound", "Loose": "inbound"}),
        ({"relations": ["causes"]}, {}),
    ]

    async def run() -> None:
        async with serving() as client:
            await side.write({REGISTRY: OVERLAY})
            await side.begin(client)
            await side.write(BY_HAND)
            for options, directions in expected:
                for extra in ({}, {"detail": "full"}, {"limit": 1}):
                    args = {"query": "harbor", "options": options, **extra}
                    served, oracle, logged = await side.ask(client, args)
                    assert (served.status, served.reason) == ("served", None), args
                    assert not unmatched(served, oracle, logged), (args, unmatched(served, oracle, logged))
                    if "limit" not in extra:
                        assert {title: held["direction"] for title, held in matches(served.reply).items()} == directions, args
            served, *_ = await side.ask(client, {"query": "harbor", "options": {"relations": ["depends_on"]}})
            held = matches(served.reply)
            assert held["Rope"]["history"] is True and "history" not in held["Sail"] and "history" not in held["Quay"]
            assert (held["Rope"]["as_of"], held["Rope"]["as_of_precision"]) == ("2021-01-01", "year")
            # An empty list asks for nothing, so every page counts.
            served, oracle, logged = await side.ask(client, {"query": "harbor", "options": {"relations": []}})
            assert not unmatched(served, oracle, logged) and "Loose" in {hit["title"] for hit in served.reply["hits"]}

    asyncio.run(run())


def test_a_search_that_the_engine_cannot_filter_goes_back_by_name(side):  # noqa: F811
    """Catches an engine that takes a relation it does not know, or relations that it cannot read whole, for no match: the
    caller would take a short answer for the whole one."""
    asked = {"query": "harbor", "options": {"relations": ["supports"]}}

    async def outcome(args: dict, **search) -> str:
        served = await asyncio.to_thread(engine_search, side.engine, side.root, args, **search)
        assert served.served or served.reply is None
        return served.reason or served.status

    def in_store(statement: str, *values) -> None:
        with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store, store:
            assert store.execute(statement, values).rowcount == 1

    async def run() -> None:
        async with serving() as client:
            await side.write({REGISTRY: OVERLAY})
            await side.begin(client)
            await side.write(BY_HAND)
            for options in (
                {"relations": ["shelters"]}, {"relations": ["supports", ""]}, {"relations": "supports"}, {"relations": [7]},
                {"relations": ["supports"], "relation_of": f"{NOTES}/Quay.md"}, {"relation_of": f"{NOTES}/Quay.md"},
                {"relations": ["supports"], "relation_direction": "both"}, {"relations": ["supports"], "relation_direction": None},
                {"relations": ["supports"] * 65}, {"relations": ["supports", "x" * 2048]},
            ):
                assert await outcome({"query": "harbor", "options": options}) == "args_unported", options
            assert await outcome(asked) == "served"
            graph = (await asyncio.to_thread(read_engine_search_state.search_frame_state, side.root))["graph"]
            assert await outcome(asked, graph={**graph, "enabled": False}) == "registry_skew"
            skewed = {"overlays": [{"path": REGISTRY, "sha256": "0" * 64}]}
            assert await outcome(asked, **skewed) == "registry_skew"
            # A name that no registry has is refused before the store is read, so nothing that the store says comes first.
            assert await outcome({"query": "harbor", "options": {"relations": ["shelters"]}}, **skewed) == "args_unported"
            # A page whose rows the store could not make can stand in any relation, whatever the query finds.
            in_store("INSERT INTO store_derivation_queue(path, revision, operation, queued_at, attempts, failed_code, retry_at, claim) "
                     "SELECT path, revision, 'derive', '2025-02-04T00:00:00Z', 1, 'invented', '9999-12-31T00:00:00Z', '' "
                     "FROM store_pages WHERE path = ?", f"{NOTES}/Loose.md")
            assert await outcome(asked) == "derivation_failed"
            assert await outcome({"query": "slip"}) == "served", "control: another search does not need that page"
            # One that only waits for its turn says so.
            in_store("UPDATE store_derivation_queue SET failed_code = NULL WHERE path = ?", f"{NOTES}/Loose.md")
            assert await outcome(asked) == "derivation_behind"
            in_store("DELETE FROM store_derivation_queue WHERE path = ?", f"{NOTES}/Loose.md")
            assert await outcome(asked) == "served", "control"
            # The relations of the pages were read with an older registry.
            in_store("UPDATE store_meta SET value = '-1' WHERE key = ?", rederive.REGISTRY_REVISION)
            assert await outcome(asked) == "registry_behind"

    asyncio.run(run())


def test_a_page_in_the_folder_of_a_collection_stands_in_no_relation(side):  # noqa: F811
    """Recall returns no page of such a folder but the manifest. Catches a hit that names one as the other end."""
    # The excerpt ends before the links: the engine hands back one that shows a link to no page.
    more = "It is old. " * 60
    filed, bell, rope = f"{BASE}/Records/Cargo/Crate.md", f"{NOTES}/Bell.md", f"{NOTES}/Rope.md"

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({
                filed: note("Crate", f"The harbor crate. {more}\n\n## Relations\n\n- supports [[{bell[:-3]}]]"),
                bell: note("Bell", f"The harbor bell. {more}\n\n## Relations\n\n- supports [[{filed[:-3]}]]\n- refines [[{rope[:-3]}]]"),
                rope: note("Rope", f"The harbor rope. {more}\n\n## Relations\n\n- supports [[{filed[:-3]}]]")})
            for names, titles in ((["supports"], set()), (["supports", "refines"], {"Bell", "Rope"})):
                served, oracle, logged = await side.ask(client, {"query": "harbor", "options": {"relations": names}})
                assert served.served and not unmatched(served, oracle, logged), unmatched(served, oracle, logged)
                assert set(matches(served.reply)) == titles
                assert filed not in json.dumps([served.reply, served.records])

    asyncio.run(run())


def test_a_source_that_another_page_replaced_stands_in_no_relation(side):  # noqa: F811
    """A person replaces a Source to take words back. Catches an engine that names it as the other end of a relation, or
    counts the page that supports it alone as one that supports anything."""
    told, bell, rope = "Fee as first told", f"{NOTES}/Bell.md", f"{NOTES}/Rope.md"
    asked = {"query": "harbor", "options": {"relations": ["supports"]}}

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            async def tool(name: str, args: dict) -> dict:
                reply = (await client.call_tool(name, args, raise_on_error=False)).structured_content
                assert "error" not in reply, reply
                return reply

            first = await tool("save_source", {"title": told, "source_kind": "session", "content": "The harbor fee is twelve marks."})
            link = f"[[{first['path'].removesuffix('.md')}]]"
            await side.write({bell: note("Bell", f"The harbor bell.\n\n## Relations\n\n- supports {link}"),
                              rope: note("Rope", f"The harbor rope.\n\n## Relations\n\n- supports {link}\n- supports [[{bell[:-3]}]]")})
            served, oracle, logged = await side.ask(client, asked)
            assert not unmatched(served, oracle, logged) and set(matches(served.reply)) == {"Bell", "Rope", told}, "control"
            old = await tool("read_page", {"page": first["path"]})
            await tool("save_source", {
                "title": "Fee", "source_kind": "session", "content": "The harbor fee is ten marks.",
                "options": {"correction": {"supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "It was ten."}}})
            await settled(side.root, [first["path"]])
            served, oracle, logged = await side.ask(client, asked)
            assert served.served and not unmatched(served, oracle, logged), unmatched(served, oracle, logged)
            assert {title: held["counterpart"] for title, held in matches(served.reply).items()} == {"Bell": rope, "Rope": bell}
            assert first["path"] not in json.dumps([served.reply, served.records])

    asyncio.run(run())


def test_a_hit_beside_the_page_of_a_collection_goes_back(side, monkeypatch):  # noqa: F811
    """The store holds no page for the file that describes a collection. Catches an engine that names one as the other end
    without a record of it, so that the door could not keep it back. Beside a hit for that file the engine can answer."""
    more, bell, rope = "It is old. " * 60, f"{NOTES}/Bell.md", f"{NOTES}/Rope.md"

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await call(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": SIGHTINGS, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
            await published(side.root)
            await settled(side.root, [SIGHTINGS])  # only a file that is there can be indexed
            await asyncio.to_thread(index, side.root, SIGHTINGS)
            await settled(side.root, [SIGHTINGS])
            links = f"- supports [[{SIGHTINGS[:-3]}]]\n- refines [[{rope[:-3]}]]"
            await side.write({bell: note("Bell", f"The old bell. {more}\n\n## Relations\n\n{links}"),
                              rope: note("Rope", f"The new rope. {more}")})
            asked = {"query": "bell", "limit": 1, "options": {"relations": ["supports"]}}
            served, oracle, _ = await side.ask(client, asked)
            assert set(matches(oracle)) == {"Bell"} and matches(oracle)["Bell"]["counterpart"] == SIGHTINGS
            assert (served.status, served.reason) == ("not_served", "page_unported")
            monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # the citations read what it holds
            await linked(side.root)
            served, oracle, logged = await side.ask(client, {**asked, "limit": 5})
            assert served.served and not unmatched(served, oracle, logged), unmatched(served, oracle, logged)
            assert set(matches(served.reply)) == {"Bell", "Cargo sightings"}, "a page that is a hit too has its record"
            served, oracle, logged = await side.ask(client, {**asked, "options": {"relations": ["refines"]}})
            assert served.served and not unmatched(served, oracle, logged), unmatched(served, oracle, logged)
            assert matches(served.reply)["Bell"]["counterpart"] == rope, "control: the same hit beside another page"

    asyncio.run(run())


def test_a_relationship_that_the_store_holds_counts(side):  # noqa: F811
    """No page writes such an edge: the store keeps it beside them. Catches an engine that leaves out the pages it joins,
    and one that reads a unit of another page as the page."""
    bell, rope, lamp = (f"{NOTES}/{name}.md" for name in ("Bell", "Rope", "Lamp"))
    ids = {path: f"00000000-0000-4000-8000-{at:012d}" for at, path in enumerate((bell, rope, lamp), 701)}
    refs = {path: memory_refs.memory_ref(held) for path, held in ids.items()}
    tide = relationships.UnitIdentity("tide-id", bell, "tide", refs[bell])

    async def relate(edge: relationships.Relationship, *units: relationships.UnitIdentity) -> None:
        change = relationships.Change(actor="owner", identities=units, added=(edge,), reason="An invented link.")
        await side.on_store(lambda: vault.batch_atomic_write((), vault_root=side.root, _relationship_change=change))
        await settled(side.root, [bell, rope, lamp])

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({path: note(Path(path).stem, f"The harbor.\n\n## Rules\n\n- [rule] Check it. ^{anchor}", exomem_id=ids[path])
                              for path, anchor in ((bell, "tide"), (rope, "knot"), (lamp, "wick"))})
            asked = {"query": "harbor", "options": {"relations": ["supports"]}}
            served, oracle, logged = await side.ask(client, asked)
            assert served.served and not unmatched(served, oracle, logged) and not matches(oracle), "control"
            await relate(relationships.Relationship(
                "to-page", "tide-id", "supports", target_page_path=rope, target_page_ref=refs[rope]), tide)
            for direction, expected in (("any", {"Bell": "outbound", "Rope": "inbound"}), ("inbound", {"Rope": "inbound"})):
                args = {"query": "harbor", "options": {"relations": ["supports"], "relation_direction": direction}}
                served, oracle, logged = await side.ask(client, args)
                assert served.served and not unmatched(served, oracle, logged), (served.reason, unmatched(served, oracle, logged))
                assert {title: held["direction"] for title, held in matches(served.reply).items()} == expected
            await relate(relationships.Relationship("to-unit", "tide-id", "refines", "wick-id"),
                         relationships.UnitIdentity("wick-id", lamp, "wick", refs[lamp]))
            served, oracle, _ = await side.ask(client, {"query": "harbor", "options": {"relations": ["refines"]}})
            assert set(matches(oracle)) == {"Bell", "Lamp"}
            assert (served.status, served.reason) == ("not_served", "page_unported")

    asyncio.run(run())


def test_a_relation_narrows_a_search_for_kinds_of_files_and_one_with_a_pack(side):  # noqa: F811
    """Catches a search that keeps the pages of the relation or those of the kind, and not only those of both."""
    folder = f"{BASE}/Evidence/harbor"
    kinds = {"chart.png": "image", "loose.png": "image", "log.pdf": "document"}

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            links = "\n".join(f"- supports [[{folder}/{name}]]" for name in ("chart.png", "log.pdf"))
            await side.write({f"{NOTES}/Bell.md": note("Bell", f"The harbor bell.\n\n## Relations\n\n{links}")} | {
                f"{folder}/{name}.md": file_page(at, name.split(".")[0].title(), "The harbor.", media_type=kind,
                                                 evidence_file=f"{folder}/{name}")
                for at, (name, kind) in enumerate(kinds.items(), 801)})
            for more, titles in (({}, {"Bell", "Chart", "Log"}), ({"file_types": ["image"]}, {"Chart"}),
                                 ({"file_types": ["document"]}, {"Log"}), ({"file_types": ["image", "document"]}, {"Chart", "Log"})):
                args = {"query": "harbor", "options": {"relations": ["supports"]}, **more}
                served, oracle, logged = await side.ask(client, args)
                assert served.served and not unmatched(served, oracle, logged), (more, served.reason, unmatched(served, oracle, logged))
                assert set(matches(served.reply)) == {hit["title"] for hit in served.reply["hits"]} == titles, more
                deep = await same_deep_search(client, side.engine, side.root, side.log, args)
                assert set(matches(deep)) == titles and "pack" in json.dumps(deep), more

    asyncio.run(run())


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_relation_keeps_the_pictures_that_rank_by_what_they_show(side, tmp_path, monkeypatch):  # noqa: F811
    """Catches a lane of pictures that gives a place to one without the relation, or is as deep as an unfiltered one."""
    install_encoder(tmp_path / "model", monkeypatch)
    install_picture_encoder(monkeypatch)
    folder = f"{BASE}/Evidence/harbor"
    names = [f"scan-{at}.png" for at in range(70)]

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            links = "\n".join(f"- supports [[{folder}/{name}]]" for name in names[1::2])
            texts = {f"{NOTES}/Bell.md": note("Bell", f"The old bell.\n\n## Relations\n\n{links}")}
            for at, name in enumerate(names, 1):
                texts[f"{folder}/{name}.md"] = file_page(at, f"Scan {at - 1}", "A picture without words.", media_type="image",
                                                         evidence_file=f"{folder}/{name}")
            await side.write(texts)
            await embedded(side.root)
            encoder, rng = clip_query.OnnxClipQueryEncoder(), np.random.default_rng(3)
            index, [kelp] = clip_index.ClipIndex(side.root), encoder.encode(["kelp"])
            for at, name in enumerate(names):
                # The first pictures show the word, and only every other one of all is in the relation.
                vector = kelp * (at < 4) + 0.6 * rng.standard_normal(clip_index.CLIP_DIM).astype(np.float32) / clip_index.CLIP_DIM**0.5
                index.upsert(f"{folder}/{name}", vector / np.linalg.norm(vector), 1.0)
            await warmed(client, side.engine, side.root)
            for more in ({}, {"file_types": ["image"]}):
                for relations, there in ((None, {names[at] for at in range(4)}), (["supports"], {names[1], names[3]})):
                    options = {"options": {"relations": relations}} if relations else {}
                    row = await compared(client, side.engine, side.root, side.log, {"query": "kelp", "limit": 40, **more, **options})
                    ranked = {Path(hit["path"]).stem for hit in row["top_k"] if "clip_rank" in hit["signals"]}
                    assert there <= ranked and (not relations or ranked <= set(names[1::2])), (more, relations, ranked)

    readiness.reset()
    try:
        asyncio.run(run())
    finally:
        readiness.reset()


# --- A large vault -----------------------------------------------------------------------------

#: The pages of the large vault and the links of each; and the most memory that one search may take in it. The pages alone
#: take part of that. An engine that holds every edge at once takes far more.
PAGES, LINKS, MOST_MB = 20_000, 10, 90


def copied(store: sqlite3.Connection, rng: random.Random, page: str) -> None:
    """Copy the stored rows of ``page``, which has ``LINKS`` links, to ``PAGES`` more pages. Each copy links others of them.

    The store would take many minutes to write and derive so many pages. The engine reads the same rows either way."""
    def rows(table: str, column: str) -> tuple[list[str], list[list]]:
        found = store.execute(f"SELECT * FROM {table} WHERE {column} = ?", (page,))
        return [name for name, *_ in found.description], [list(row) for row in found]

    [[node]] = store.execute("SELECT node_key FROM graph_nodes WHERE path = ? AND kind = 'file'", (page,))
    copies = [f"{NOTES}/Copy {at:05}.md" for at in range(PAGES)]
    keys = [node.replace(page, copy) for copy in copies]
    assert len(set(keys)) == PAGES, "control: a page's node is named after its path"
    for table, column in (("store_pages", "path"), ("pages", "path"), ("graph_nodes", "path"), ("graph_edges", "source_path")):
        names, held = rows(table, column)
        if table == "graph_nodes":
            held = [row for row in held if row[names.index("node_key")] == node]
        if table == "graph_edges":
            held = [row for row in held if row[names.index("relation_type")] == "links_to"]
            assert len(held) == LINKS and all(row[names.index("src_key")] == node for row in held), held

        def fresh(table: str, names: list[str], held: list[list]):
            for copy, key in zip(copies, keys, strict=True):
                targets = rng.sample(keys, LINKS)
                for at, row in enumerate(held):
                    made = {name: value.replace(page, copy) if isinstance(value, str) else value
                            for name, value in zip(names, row, strict=True)}
                    if table == "graph_edges":
                        made |= {"edge_key": f"{key} to {at}", "src_key": key, "dst_key": targets[at], "dst_page_key": targets[at]}
                    yield list(made.values())

        store.executemany(f"INSERT INTO {table}({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", fresh(table, names, held))


@pytest.mark.skipif(sys.platform != "linux", reason="reads the memory of a process from /proc")
def test_a_search_by_the_most_common_relation_holds_no_edge_of_a_large_vault(side, engine):  # noqa: F811
    """Catches an engine whose memory grows with the edges of the relation: each page has many, and shows one of them."""
    process, _ = engine
    asked = {"query": "quay", "options": {"relations": ["links_to"]}}
    texts = {f"{NOTES}/Shed {at}.md": note(f"Shed {at}", "It is old.") for at in range(LINKS)}
    links = " ".join(f"[[{path.removesuffix('.md')}]]" for path in texts)
    texts[f"{NOTES}/Quay.md"] = note("Quay", f"A quay. {'It is old. ' * 60}\n\n{links}")

    def peak_mb() -> float:
        lines = Path(f"/proc/{process.pid}/status").read_text(encoding="utf-8").splitlines()
        return next(int(line.split()[1]) / 1024 for line in lines if line.startswith("VmHWM:"))

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write(texts)
            served, oracle, logged = await side.ask(client, asked)
            assert served.served and not unmatched(served, oracle, logged), (served.reason, unmatched(served, oracle, logged))
            assert "Quay" in matches(oracle)
            with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store, store:
                copied(store, random.Random(20250204), f"{NOTES}/Quay.md")
            started = time.monotonic()
            large = await asyncio.to_thread(engine_search, side.engine, side.root, asked)
            took = time.monotonic() - started
            assert large.served and large.reply == served.reply, large
            assert peak_mb() < MOST_MB, f"the engine took {peak_mb():.0f} MB, and {took:.2f} s"

    asyncio.run(run())


# --- Drawn vaults ------------------------------------------------------------------------------

#: What a page writes for a relation: shipped keys, the vault's own, other spellings, and a word that no registry has.
WRITTEN = ("supports", "contradicts", "Depends on", "depends_on", "links_to", "relates_to", "refines", "core.supports", "guards",
           "harbor.shelters", "harbor.flanks", "harbor.moors_to", "harbor.berths_at", "harbor.lay_by", "nonsense word")
#: What a caller asks for: the same names, and shipped ones that only front matter states.
WANTED = (*WRITTEN[:-1], "Supports", "supersedes", "derived_from", "evidenced_by", "blocks")
NAMES = ("Quay", "Shed", "Crane", "Barrel", "Winch", "Lamp", "Rope", "Sail", "Pier", "Mast", "Buoy", "index", "log")
FOLDERS = (NOTES, NOTES, NOTES, f"{BASE}/Notes/Patterns", f"{BASE}/Sources/Articles", f"{BASE}/Entities/People", "Outside")
WORDS = "harbor tide kelp crane winch barrel lantern quay pilot".split()
VIDEO = f"{BASE}/Evidence/harbor/call.mp4"


def drawn_page(rng: random.Random, title: str, paths: list[str]) -> str:
    def link() -> str:
        path = rng.choice(paths).removesuffix(".md")
        return f"[[{rng.choice((path, path, path, 'No such page'))}{rng.choice(('', '', '', '#Decision', '|the other'))}]]"

    def relation() -> str:
        return f"{rng.choice(WRITTEN)}{rng.choice((':', ':', ''))} {link()}"

    parts = [" ".join(rng.choices(WORDS, k=rng.randint(1, 9)))]
    if rng.random() < 0.6:
        parts.append(f"## {rng.choice(('Relations', 'Relations', 'Ties'))}\n\n" + "\n".join(f"- {relation()}" for _ in range(rng.randint(1, 4))))
    for heading in rng.sample(("Decision", "Open question", "Weather"), rng.randint(0, 2)):
        rows = [f"- id: {heading[:2].lower()}{rng.randint(1, 99)}"]
        for row, days in (("as_of", ("2020-02-03", "2021-01-01", "soon")), ("until", ("2023-12-31", "2999-12-31", "2024-2-1"))):
            if rng.random() < 0.6:
                rows.append(f"- {row}: {rng.choice(days)}")
                if rng.random() < 0.5:
                    rows.append(f"- {row}_precision: {rng.choice(('year', 'month', 'on_or_before', 'fortnight'))}")
        rows.append(f"- relations: {rng.choice(WRITTEN)}: {link()}")
        parts.append(f"## {heading}\n" + "\n".join(rows) + f"\n\nThe {rng.choice(WORDS)} holds.")
    if rng.random() < 0.4:
        parts.append(f"## Observations\n\n- [finding] The {rng.choice(WORDS)} is near {link()} #kelp")
    front = {"type": rng.choice(("insight", "insight", "pattern", "source")), "tags": rng.choice(([], ["kelp"]))}
    for field in ("supersedes", "related", "sources", "evidence"):
        if rng.random() < 0.12:
            front[field] = [link().split("#")[0].split("|")[0].rstrip("]") + "]]"]
    return note(title, "\n\n".join(parts), **front)


def frames(rng: random.Random, paths: list[str]) -> dict[str, str]:
    """A video with two of its pictures, and a text in two parts. The page of a picture and a part have relations too."""
    def related(text: str) -> str:
        return f"{text}\n\n## Relations\n\n- {rng.choice(WRITTEN)}: [[{rng.choice(paths).removesuffix('.md')}]]"

    made = {f"{VIDEO}.md": file_page(900, "Harbor call", rng.choice((related("harbor call"), "harbor call")),
                                     media_type="video", evidence_file=VIDEO)}
    for second in (1, 48):
        frame = f"{VIDEO}.frame-{second}.png"
        made[f"{frame}.md"] = file_page(900 + second, f"Harbor call at {second}", related("harbor flags"), parent_media=VIDEO,
                                        media_type="image", evidence_file=frame, frame_ts=float(second))
    text = f"{BASE}/Evidence/harbor/log.pdf"
    made[f"{text}.md"] = file_page(980, "Harbor book", "harbor book", media_type="document", evidence_file=text,
                                   extraction_parts=2, next_part=".log.pdf.parts/part-02.md")
    made[f"{BASE}/Evidence/harbor/.log.pdf.parts/part-02.md"] = extraction_parts.render_part(
        artifact_name="log.pdf", source_name="log.pdf.md", inherited={"type": "source"}, number=2, total=2,
        text=related("harbor tide"), next_link=None, exomem_id="00000000-0000-4000-8000-000000000982", date_iso="2025-02-04")
    return made


def drawn_search(rng: random.Random) -> dict:
    options: dict = {"relations": rng.choices(WANTED, k=rng.choice((1, 1, 1, 2, 3)))}
    if rng.random() < 0.6:
        options["relation_direction"] = rng.choice(("any", "outbound", "inbound"))
    if rng.random() < 0.3:
        options["scope"] = rng.choice(("vault", "kb"))
    if rng.random() < 0.1:
        options["exclude_file_types"] = ["image"]
    words = rng.choices((*WORDS, *NAMES), k=rng.choice((1, 1, 2, 3)))
    args = {"query": rng.choice(("", "", "", "latest ", "links to ")) + " ".join(words), "options": options}
    if rng.random() < 0.4:
        args["limit"] = rng.choice((1, 2, 3, 100))
    if rng.random() < 0.4:
        args["detail"] = "full"
    if rng.random() < 0.2:
        args["types"] = rng.sample(("insight", "pattern", "source"), rng.randint(1, 2))
    if rng.random() < 0.1:
        args["tags"] = ["kelp"]
    return args


@pytest.mark.parametrize("seed", range(4))
def test_drawn_vaults_and_searches_for_relations_agree(side, seed):  # noqa: F811
    """Each difference prints its search and its vault. Every reason for which a search goes back is one that is known."""
    rng, outcomes, shapes = random.Random(20250204 + seed), Counter(), Counter()
    texts: dict[str, str] = {}

    async def run() -> None:
        async with serving() as client:
            await side.write({REGISTRY: OVERLAY})
            await side.begin(client)
            paths = [f"{rng.choice(FOLDERS)}/{name}{number}.md" for name in NAMES[:11] for number in ("", " 2")]
            paths += [f"{BASE}/index.md"] if seed == 1 else []
            for _round in range(3):
                pages = {path: drawn_page(rng, Path(path).stem, paths) for path in rng.sample(paths, len(paths) * 2 // 3)}
                if seed % 2:
                    pages |= frames(rng, paths)
                await side.write(pages)
                texts.update(pages)
                for _ in range(45):
                    args = drawn_search(rng)
                    served, oracle, logged = await side.ask(client, args)
                    outcomes[served.reason or served.status] += 1
                    if served.served:
                        found = unmatched(served, oracle, logged)
                        assert not found, json.dumps({"args": args, "found": found, "texts": texts}, indent=1)
                        for held in matches(oracle).values():
                            shapes.update([held["matched_via"], held["direction"], *(held.keys() & {"history", "until", "as_of"})])
                        shapes["none"] += not oracle["hits"]

    asyncio.run(run())
    assert outcomes["served"] > 60, outcomes
    assert set(outcomes) <= {"served", "page_unported"}, outcomes
    assert {"relation_type", "replacement", "parent_relation", "outbound", "inbound", "history", "none"} <= set(shapes), shapes


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_drawn_searches_for_relations_agree_when_pages_rank_by_their_vectors(side, tmp_path, monkeypatch):  # noqa: F811
    """Catches a lane by meaning that is as deep as an unfiltered one, or that gives a place to a page without the relation."""
    rng, outcomes = random.Random(20250204), Counter()
    install_encoder(tmp_path / "model", monkeypatch)

    async def run() -> None:
        async with serving() as client:
            await side.write({REGISTRY: OVERLAY})
            await side.begin(client)
            paths = [f"{rng.choice(FOLDERS[:6])}/{name}{number}.md" for name in NAMES[:11] for number in ("", " 2")]
            await side.write({path: drawn_page(rng, Path(path).stem, paths) for path in paths})
            await embedded(side.root)
            await warmed(client, side.engine, side.root)
            for _ in range(60):
                args = drawn_search(rng)
                args.pop("detail", None)  # its scores differ in their last place
                args["options"]["rerank"] = False
                served = await asyncio.to_thread(engine_search, side.engine, side.root, args)
                outcomes[served.reason or served.status] += 1
                if served.served:
                    row = await compared(client, side.engine, side.root, side.log, args)
                    outcomes["by meaning"] += any("vector_rank" in hit["signals"] for hit in row["top_k"])

    readiness.reset()
    try:
        asyncio.run(run())
    finally:
        readiness.reset()
    assert outcomes["served"] > 30 and outcomes["by meaning"] > 15, outcomes
    assert set(outcomes) <= {"served", "by meaning", "page_unported", "vector_lane"}, outcomes
