"""The typed graph around a page or around units (``graph_context``) through Python and through the built read engine.

Python is the oracle, as in ``test_read_page_parity``, whose vault, frame and engine this file uses: the engine gives
Python's reply byte for byte, or refuses with one reason. Each test runs in both layouts of a vault.

``PYTHONPATH=src:tests pytest -p conftest native/test_graph_context_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import unicodedata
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
    read_engine_client,
    read_engine_graph_context_state,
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


def entity(at: int, title: str, kind: str = "person", body: str = "", **front) -> str:
    return page(at, title, body, **{"type": "entity", "entity_type": kind, "status": "active", **front})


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

    def rows(self, sql: str, *values) -> list[tuple]:
        with closing(sqlite3.connect(f"file:{connection.store_path(self.root)}?mode=ro", uri=True)) as store:
            return store.execute(sql, values).fetchall()

    async def settled(self) -> None:
        """Wait until the derived rows reflect every page and every overlay, as Python's own replies prove it."""
        def current() -> bool:
            with closing(sqlite3.connect(f"file:{connection.store_path(self.root)}?mode=ro", uri=True)) as store:
                waits = store.execute("SELECT EXISTS(SELECT 1 FROM store_derivation_queue)").fetchone()[0]
                return not waits and rederive.read(store).state == rederive.CURRENT

        async with asyncio.timeout(300):
            while not await asyncio.to_thread(current):
                await asyncio.sleep(0.05)

    def state(self, held: dict) -> dict:
        with capabilities.active_surface(SURFACE):
            return {
                **held,
                "search": read_engine_search_state.search_frame_state(self.root),
                "graph_context": read_engine_graph_context_state.graph_context_frame_state(self.root),
            }

    async def ask(self, args: dict, **frame):
        return await asyncio.to_thread(
            engine_read, self.engine, self.root, args, "graph_context", **{"state": self.state, **frame})

    async def oracle(self, args: dict) -> dict:
        def read() -> dict:
            with capabilities.active_surface(SURFACE):
                return commands.op_graph_context(self.root, **args)
        return json.loads(json.dumps(await asyncio.to_thread(read)))

    async def equal(self, args: dict, served) -> dict:
        """Python's reply, which the engine gave too. Each page that it names and the vault holds has a record, by which
        the door decides whether the reply may leave."""
        oracle = await self.oracle(args)
        same_reply(oracle, served, str(args))
        assert json.dumps(served.reply) == json.dumps(oracle), (args, "every key comes in Python's order")
        named = {node["path"] for node in [*oracle["seeds"], *oracle["nodes"]]} | {
            key.removeprefix("file:") for edge in oracle["edges"] for key in (edge["src_key"], edge["dst_key"])}
        held = {path for (path,) in self.rows("SELECT path FROM store_pages")}
        assert named & held <= {record["path"] for record in served.records}, args
        self.served += 1
        return oracle

    async def around(self, path: str | None = None, **args) -> dict:
        """The graph around a page, or that of a call without one, which the engine and Python give alike."""
        args = args if path is None else {"path": path, **args}
        return await self.equal(args, await self.ask(args))

    async def tried(self, **args) -> str | None:
        """Why the engine hands this call back, or None where it gives Python's reply."""
        served = await self.ask(args)
        if served.status == "served":
            await self.equal(args, served)
        return served.reason

    async def left(self, reason: str, path: str | None = None, *, python_fails: bool = False, frame: dict | None = None, **args) -> None:
        args = args if path is None else {"path": path, **args}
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


def change(side: Side, sql: str, *values) -> None:
    """Set a state of the derived rows that only an interrupted pass leaves."""
    with closing(sqlite3.connect(connection.store_path(side.root))) as store, store:
        store.execute(sql, values)


def fail_derivation(side: Side, path: str) -> None:
    """Leave the stored page at `path` as one whose rows the store could not make, and tries to make again much later."""
    change(side, "INSERT INTO store_derivation_queue(path, revision, operation, queued_at, claim, attempts, failed_code, retry_at) "
                 "SELECT path, revision, 'derive', '2026-01-01T00:00:00Z', '', 9, 'derivation_failed', '9999-12-31T00:00:00Z' "
                 "FROM store_pages WHERE path = ?", path)


def silence(side: Side, at: int) -> None:
    """Record that another page replaced this one. The name of the receipt alone decides that."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{page_id(at)}.json").write_text("{}")


def overlay(side: Side, name: str, held: dict) -> dict[str, str]:
    return {f"{side.base}_Schema/{name}": yaml.safe_dump(held, sort_keys=False)}


def titles(graph: dict) -> set[str]:
    return {node["title"] for node in graph["nodes"] if node["kind"] == "file"}


def relations(graph: dict) -> set[str]:
    return {edge["relation_type"] for edge in graph["edges"]}


#: A kind of unit that the invented vault adds in its own words.
BED = {"bed": {"description": "Where it stands.", "aliases": ["plot"], "heading_aliases": ["Border"]}}


def related(*lines: str) -> str:
    return "\n## Relations\n" + "".join(f"- {line}\n" for line in lines)


# --- the walk ---------------------------------------------------------------------------------


def test_the_walk_takes_a_chain_a_ring_a_star_and_two_ways_level_by_level(side):
    notes = side.notes
    chain = ["Zinc rule", "Ash mallet", "Yew bow", "Birch spoon", "Willow basket", "Cedar chest", "Vine hook"]
    ring = ["Rake", "Adze", "Plumb bob"]
    pages = {
        **{f"{notes}/{name}.md": page(100 + at, name, f"Next is [[{following}]].")
           for at, (name, following) in enumerate(zip(chain, [*chain[1:], "Nothing here"], strict=True))},
        **{f"{notes}/{name}.md": page(110 + at, name, related(f"supports [[{ring[(at + 1) % 3]}]]"))
           for at, name in enumerate(ring)},
        f"{notes}/Hub.md": page(120, "Hub", "\n\n".join(f"[[Spoke {at}]]" for at in (7, 3, 5, 1, 10, 6, 9, 2, 4, 8))),
        **{f"{notes}/Spoke {at}.md": page(120 + at, f"Spoke {at}", "[[Rim]]") for at in range(1, 11)},
        f"{notes}/Rim.md": page(140, "Rim", "[[Hub]]"),
    }

    async def scenario():
        await side.fill(pages)
        sizes = [len(titles(await side.around(f"{notes}/Zinc rule.md", depth=depth))) for depth in range(-1, 7)]
        assert sizes[:2] == [1, 1] and sizes[6] == sizes[7] and sizes == sorted(sizes) and sizes[6] > sizes[2], sizes
        for depth in range(5):
            await side.around(f"{notes}/Rake.md", depth=depth)
            await side.around(f"{notes}/Hub.md", depth=depth)
            await side.around(f"{notes}/Birch spoon.md", depth=depth, traversal_profile="all")
        whole = await side.around(f"{notes}/Hub.md", depth=2)
        nodes, edges = len(whole["nodes"]), len(whole["edges"])
        cut = set()
        for most in {1, 2, 5, nodes - 1, nodes, nodes + 1}:
            cut |= {text.split(" capped")[0] for text in (await side.around(f"{notes}/Hub.md", depth=2, max_nodes=most))["truncation"]}
        for most in {-1, 0, 1, 6, edges - 1, edges, edges + 1}:
            cut |= {text.split(" capped")[0] for text in (await side.around(f"{notes}/Hub.md", depth=2, max_edges=most))["truncation"]}
        both = await side.around(f"{notes}/Hub.md", depth=5, max_nodes=1, max_edges=1)
        assert cut == {"nodes", "edges"} and "edge inspection capped at 8 records" in both["truncation"], (cut, both["truncation"])

    run(side, scenario)


def test_an_edge_has_the_meaning_its_page_and_its_unit_give_it(side):
    notes, base = side.notes, side.base
    pages = {
        f"{notes}/Oak bench.md": page(
            1, "Oak bench",
            "Uses [[Hand plane]] and [[No such tool]] and [[Hand plane#^cut]], [[Hand plane#Setting]], [[Hand plane#^nobody]].\n\n"
            "## Observations\n- [finding] The plane cuts well ^cut\n- [decision] Keep the plane sharp (context here) #tools #edge\n\n"
            "## Risk\n- as_of: 2025-03-02\n- until: 2025-06-01\n- relations: supports: [[Hand plane]], part_of: [[Workshop#^cut]]\n\nThe iron may slip.\n"
            + related("supports [[Hand plane]]", "made_with [[Hand plane]]", "part_of [[Workshop]]", "Part Of: [[Workshop#^cut]]",
                      "core:supports [[Workshop]]", "supports [[Hand plane]] and [[Workshop]]",
                      "supports [[Hand plane#^cut]]", "part_of [[Hand plane#Setting]]", "part_of [[Hand plane#^nobody]]"),
            sources=[f"[[{base}Sources/Articles/Timber]]"], evidence="[[Photo-of the_bench]]"),
        f"{notes}/Hand plane.md": page(
            2, "Hand plane", "Goes with [[Oak bench]].\n\n## Setting\nLow.\n\n## Observations\n- [finding] It cuts thin ^cut\n"
            + related("supports [[Oak bench]] (as measured)", "refutes [[No such tool]]")),
        f"{notes}/Workshop.md": page(None, "Workshop", "See [[Mira Vane]]. ^cut\n\n[[Oak bench#^cut]]"),
        f"{base}Entities/People/Mira Vane.md": entity(4, "Mira Vane", body="Works at [[Oak bench]]."),
        f"{base}Entities/People/Unknown kind.md": entity(5, "Unknown kind", "no such type", body="Works at [[Oak bench]]."),
        f"{base}Sources/Articles/Timber.md": page(6, "Timber", "Text on timber.", type="source"),
    }

    async def scenario():
        await side.fill(pages)
        for path in pages:
            for depth in (0, 1, 2, 3):
                await side.around(path, depth=depth)
        bench = await side.around(f"{notes}/Oak bench.md", depth=2)
        assert {"supports", "part_of"} <= relations(bench) and bench["warnings"], bench["warnings"]
        assert {"unresolved", "file"} <= {node["kind"] for node in bench["nodes"]}
        assert {"unit"} <= {edge["metadata"].get("fragment_resolution") for edge in bench["edges"]}
        # A call names a page by its path or by its reference. Python looks up no title here, so a title is left to it.
        assert await side.around(f"evermatter://memory/{page_id(1)}", depth=2) == bench
        await side.left("name_unresolved", "Oak bench", depth=2)
        assert await side.tried(path=f"{notes}/Oak bench", depth=2) in (None, "name_unresolved")

    run(side, scenario)


def test_a_replaced_page_is_no_seed_no_neighbour_and_no_step(side):
    notes = side.notes
    pages = {
        f"{notes}/Near.md": page(11, "Near", "[[Middle]]"),
        f"{notes}/Middle.md": page(12, "Middle", "[[Far]] [[Near]]"),
        f"{notes}/Far.md": page(13, "Far", "[[Middle]]"),
    }

    async def scenario():
        await side.fill(pages)
        assert titles(await side.around(f"{notes}/Near.md", depth=3)) == {"Near", "Middle", "Far"}
        silence(side, 12)
        for depth in (1, 3):
            assert titles(await side.around(f"{notes}/Near.md", depth=depth)) == {"Near"}
            assert titles(await side.around(f"{notes}/Far.md", depth=depth)) == {"Far"}
        await side.left("replaced", f"{notes}/Middle.md")
        # Nor do the links of replaced pages use up what the walk may look at.
        await side.fill({f"{notes}/Old {at}.md": page(14 + at, f"Old {at}", "[[Near]]") for at in range(6)})
        small, capped = {"path": f"{notes}/Near.md", "max_nodes": 1, "max_edges": 0}, "edge inspection capped at 4 records"
        assert capped in (await side.around(**small))["truncation"]
        for at in range(6):
            silence(side, 14 + at)
        assert capped not in (await side.around(**small))["truncation"]

    run(side, scenario)


# --- what a call and the vault filter by ------------------------------------------------------


def test_a_relation_a_kind_and_a_profile_narrow_the_walk(side):
    notes, people = side.notes, f"{side.base}Entities/People"
    firms = f"{side.base}Entities/Organizations"
    pages = {
        f"{notes}/Lathe.md": page(21, "Lathe", "With [[Mira Vane]], [[Quay works]], [[Chisel]].\n\n## Observations\n- [finding] It turns ^turn\n"
                                  + related("supports [[Chisel]]", "contradicts [[Mandrel]]", "part_of [[Quay works]]", "oils [[Chisel]]")),
        f"{notes}/Chisel.md": page(22, "Chisel", related("supports [[Mandrel]]", "part_of [[Lathe]]")),
        f"{notes}/Mandrel.md": page(23, "Mandrel", "[[Lathe]]"),
        f"{people}/Mira Vane.md": entity(24, "Mira Vane", body="[[Quay works]] and [[Lathe]]"),
        f"{firms}/Quay works.md": entity(25, "Quay works", "organization", body="[[Chisel]]"),
    }

    async def scenario():
        await side.fill(pages)
        lathe = f"{notes}/Lathe.md"
        for given in (["supports"], ["Supports:"], ["core:part_of", "supports", "supports"], ["no such relation"], [""], [],
                      ["contradicts", "", "part-of"]):
            for depth in (1, 2):
                await side.around(lathe, depth=depth, relation_types=given)
        assert relations(await side.around(lathe, depth=2, relation_types=["supports"])) == {"supports"}
        for given in (["file"], ["observation"], ["unresolved"], ["file", "observation"], ["No such kind"], []):
            await side.around(lathe, depth=2, node_types=given)
        profiles = read_engine_graph_context_state.graph_context_frame_state(side.root)["traversal"]["profiles"]
        assert len(profiles) > 1
        for name in profiles:
            for bounds in ({}, {"max_nodes": 200, "max_edges": 400, "depth": 5}, {"max_nodes": 3, "max_edges": 2}):
                await side.around(lathe, traversal_profile=name, **bounds)
        await side.left("args_unported_traversal_profile", lathe, traversal_profile="no such profile", python_fails=True)

    run(side, scenario)


def test_the_vaults_own_relations_and_profiles_decide(side):
    notes = side.notes
    extensions = {
        "shop.sharpens": {"parent": "supports", "description": "Keeps an edge", "aliases": ["whets", "hones"]},
        "shop.old_oil": {"description": "Oils", "status": "deprecated", "replaced_by": "shop.sharpens",
                         "parent": "supports"},
        "shop.trial": {"parent": "supports", "description": "A trial", "scope": {"page_types": ["experiment"]}},
        "shop.bound": {"parent": "part_of", "description": "Fixed", "scope": {"source_kinds": ["file"], "origins": ["semantic_relation"]}},
    }
    pages = {
        **overlay(side, "relation-registry.yaml", {"schema_version": 1, "extensions": extensions}),
        **overlay(side, "traversal-profiles.yaml", {"schema_version": 1, "profiles": {
            "shop": {"extends": "epistemic", "add_relations": ["part_of"], "remove_relations": ["contradicts"],
                     "direction": "outgoing", "priority": ["part_of", "supports"], "max_depth": 2, "max_nodes": 4, "max_edges": 3},
            "back": {"extends": "all", "direction": "incoming", "include_extensions": False}}}),
        f"{notes}/Strop.md": page(31, "Strop", related("whets [[Knife]]", "shop.old_oil [[Knife]]", "shop.trial [[Knife]]",
                                                      "shop.bound [[Bench]]", "contradicts [[Bench]]", "supports [[Bench]]")),
        f"{notes}/Knife.md": page(32, "Knife", related("hones [[Bench]]", "shop.trial [[Strop]]"), type="experiment"),
        f"{notes}/Bench.md": page(33, "Bench", related("supports [[Strop]]", "part_of [[Knife]]") + "\n[[Strop]]"),
    }

    async def scenario():
        await side.fill(pages)
        seen = set()
        for path in (f"{notes}/Strop.md", f"{notes}/Knife.md", f"{notes}/Bench.md"):
            for profile in (None, "all", "shop", "back"):
                for depth in (1, 5):
                    seen |= relations(await side.around(path, depth=depth, traversal_profile=profile))
            for given in (["shop.sharpens"], ["whets"], ["shop.old_oil"], ["supports"], ["shop.trial", "supports"]):
                graph = await side.around(path, depth=2, relation_types=given)
                seen |= {edge.get("matched_via") for edge in graph["edges"]}
        assert {"shop.sharpens", "shop.old_oil", "shop.trial", "replacement", "parent_relation", "relation_type"} <= seen, seen
        # The file of the profiles changed since the worker read it.
        def older(state: dict) -> dict:
            state = side.state(state)
            state["graph_context"]["traversal"]["sha256"] = "0" * 64
            return state
        await side.left("registry_skew", f"{notes}/Bench.md", frame={"state": older})

    run(side, scenario)


# --- names and headers ------------------------------------------------------------------------


def test_each_spelling_of_a_link_leads_where_python_leads(side):
    notes, short = side.notes, side.notes.removeprefix(side.base)
    composed, decomposed = "Caf\u00e9 table", unicodedata.normalize("NFD", "Caf\u00e9 table")
    links = ["[[saw]]", "[[SAW]]", "[[Saw.MD]]", "[[Saw.md.md]]", f"[[{short}/Saw]]", f"[[{notes}/Saw.md|the saw]]", f"[[{decomposed}]]",
             "[[Saw blade kit]]", "[[Kit.md]]", "[[Saw#]]", "[[ Saw ]]"]
    pages = {
        f"{notes}/Saw.md": page(41, "Saw blade kit", "It cuts."),
        f"{notes}/{composed}.md": page(42, composed, "Stands."),
        f"{notes}/Kit.md": page(43, "Kit", "").rstrip("\n"),
        f"{notes}/Only header.md": "---\ntype: insight\n---\n",
        f"{notes}/Empty.md": "",
        f"{notes}/No header.md": "Cuts with [[Saw]].",
        **{f"{notes}/Link {at}.md": page(50 + at, f"Link {at}", f"To {link}." + related(f"supports {link}")) for at, link in enumerate(links)},
    }

    async def scenario():
        await side.fill(pages)
        served = refused = 0
        for path in pages:
            reason = await side.tried(path=path, depth=2)
            served, refused = served + (reason is None), refused + (reason is not None)
            assert reason in {None, "name_unresolved", "page_unported"}, (path, reason)
        assert served >= 12, (served, refused)
        for path in (f"{notes}/Saw.md", f"{notes}/Kit.md", f"{notes}/No header.md", f"{notes}/Link 0.md", f"{notes}/Only header.md"):
            await side.around(path, depth=2)

    run(side, scenario)


def test_a_link_to_a_line_ends_where_the_vaults_own_words_put_the_line(side):
    """The rows of the store know the shipped words alone, by which another line, or none, has the name."""
    notes = side.notes
    pages = {
        **overlay(side, "semantic-language-registry.yaml", {"schema_version": 1, "kinds": BED}),
        f"{notes}/Tansy.md": page(
            61, "Tansy", "\n## Observations\n- [finding] It came up ^up\n- [finding] It stands ^both\n\n"
            "## Border\n- id: edge\n\nBy the wall.\n\n## Border\n- id: both\n\nBy the gate.\n"),
        f"{notes}/Rake.md": page(62, "Rake", related(*(f"supports [[Tansy#^{name}]]" for name in ("up", "edge", "both", "nobody")))),
    }

    async def scenario():
        await side.fill(pages)
        graph = await side.around(f"{notes}/Rake.md", depth=2)
        served = {edge["metadata"]["target_fragment"].strip("#^"): edge["metadata"]["fragment_resolution"]
                  for edge in graph["edges"] if edge["metadata"].get("target_fragment")}
        assert served == {"up": "unit", "edge": "unit", "both": "ambiguous", "nobody": "missing"}
        stored = {name.strip("#^"): outcome for name, outcome in side.rows(
            "SELECT json_extract(metadata, '$.target_fragment'), json_extract(metadata, '$.fragment_resolution') FROM graph_edges "
            "WHERE source_path = ? AND json_extract(metadata, '$.target_fragment') IS NOT NULL", f"{notes}/Rake.md")}
        assert stored.keys() == served.keys() and stored != served, "the rows alone would give these ends too"
        for depth in (1, 2, 3):
            await side.around(f"{notes}/Tansy.md", depth=depth)
        await side.around(unit_ref=ref_of(graph, "edge"), depth=2)

    run(side, scenario)


def test_a_header_of_an_unusual_shape_reads_as_python_reads_it(side):
    notes = side.notes
    shapes = {
        "empty line": "relations:\n\n- supports: [[Saw]]", "no colon": "relations:\n- supports [[Saw]]", "no target": "relations:\n- supports:",
        "anchor": "sources: &a [\"[[Saw]]\"]\nevidence: *a", "folder": "sources: Insights/Saw", "bare": "sources: [Saw, saw.md]",
        "nested": "sources:\n- [[Saw]]\n- '[[Saw|a saw]]'", "twice": "sources: x\nsources: y", "number": "sources: 1.5",
    }
    pages = {
        f"{notes}/Saw.md": page(61, "Saw", "It cuts."),
        **{f"{notes}/{name}.md": f"---\ntype: insight\ntitle: {name}\n{shape}\n---\n\nSee [[Saw]].\n" for name, shape in shapes.items()},
        f"{notes}/Never closed.md": "---\ntype: insight\n\n[[Saw]]\n",
    }

    async def scenario():
        await side.fill(pages)
        for path in pages:
            await side.around(path, depth=2)

    run(side, scenario)


def test_units_are_numbered_and_named_as_python_does(side):
    notes = side.notes
    same = "- [finding] The iron slips\n"
    pages = {
        f"{notes}/Twins.md": page(71, "Twins", f"## Observations\n{same}{same}- [finding] The iron slips ^iron\n\n[[Pair#^knob]]"),
        f"{notes}/Pair.md": page(72, "Pair", "## Observations\n- [finding] One ^knob\n- [finding] Two ^knob\n\n[[Twins#^iron]]"),
    }

    async def scenario():
        await side.fill(pages)
        graph = await side.around(f"{notes}/Twins.md", depth=2)
        assert len([node for node in graph["nodes"] if node["kind"] == "observation"]) >= 3
        await side.around(f"{notes}/Pair.md", depth=2)

    run(side, scenario)


# --- what goes back to Python -----------------------------------------------------------------


def ref_of(graph: dict, anchor: str) -> str:
    return next(node["metadata"]["unit_ref"] for node in graph["nodes"] if node["anchor"] == anchor)


def test_an_address_leads_to_its_unit_or_says_why_not(side):
    notes = side.notes
    twice = "\n## Observations\n- [finding] It is planed ^once\n- [finding] It is planed\n- [finding] It is planed\n- [risk] It warps ^same\n- [risk] It splits ^same\n"
    pages = {
        f"{notes}/Teak tray.md": page(301, "Teak tray", "[[Glue pot]]\n" + twice + related("supports [[Glue pot#^hot]]")),
        f"{notes}/Glue pot.md": page(302, "Glue pot", "\n## Observations\n- [decision] Heat it slowly ^hot\n\n## Risk\n- id: burn\n\nIt burns.\n"),
        f"{notes}/No name.md": page(None, "No name", "\n## Observations\n- [finding] A page without an id ^lone\n"),
        f"{notes}/Twin one.md": page(305, "Twin one", "\n## Observations\n- [finding] One of two ^twin\n"),
        f"{notes}/Twin two.md": page(305, "Twin two", "\n## Observations\n- [finding] Two of two ^twin\n"),
    }

    async def scenario():
        await side.fill(pages)
        tray, pot = f"{notes}/Teak tray.md", f"{notes}/Glue pot.md"
        graph = await side.around(tray, depth=2)
        once, hot = ref_of(graph, "once"), ref_of(graph, "hot")
        parent = once.split("#")[0]

        async def unit(address: str, status: str, **args) -> dict:
            found = await side.around(unit_ref=address, **args)
            assert found["unit_status"] == status, (address, found)
            return found

        for args in ({}, {"path": tray}, {"path": tray, "query": "no text"}, {"depth": 0}, {"depth": 3, "max_nodes": 2},
                     {"max_edges": 0}, {"relation_types": ["supports"]}):
            assert {seed["path"] for seed in (await unit(once, "found", **args))["seeds"]} == {tray}
        assert (await unit(hot, "found", depth=2))["seeds"][0]["path"] == pot
        for kinds, categories, outcome in ((["observation"], None, "matched"), (None, ["finding", "risk"], "matched"),
                                           (["risk"], None, "excluded"), (["observation"], ["risk"], "excluded")):
            assert (await side.around(unit_ref=once, kinds=kinds, categories=categories))["unit_filter_status"] == outcome
        # Both references of the store's and of a reply's scheme lead to the unit.
        for scheme in ("exomem", "evermatter"):
            await unit(f"{scheme}://{once.split('://')[1]}", "found")
        same = {node["metadata"]["unit_ref"] for node in graph["nodes"] if node["metadata"].get("category") in ("risk", "finding")}
        for address in sorted(same - {None}):
            assert (await side.around(unit_ref=address))["unit_status"] in ("found", "stale", "missing")
        for name in ("same", "nobody", "unit-" + "0" * 64, ""):
            missing = await side.around(unit_ref=f"{parent}#{name}")
            assert missing["seeds"] == [] and missing["warnings"][0]["reasons"] == {"missing_current_unit": 1}, missing
        await unit("#once", "missing", path=tray)
        await unit("no address", "missing", path=tray)
        for address in ("no address", f"{parent[:-1]}9#once"):
            await unit(address, "missing")
        await side.left("args_unported", unit_ref="")
        await side.left("name_unresolved", unit_ref=once, path=pot)
        twin = next(node["metadata"]["unit_ref"] for node in (await side.oracle(
            {"path": f"{notes}/Twin one.md"}))["nodes"] if node["anchor"] == "twin")
        await side.left("name_unresolved", unit_ref=twin)
        lone = ref_of(await side.around(f"{notes}/No name.md"), "lone")
        await side.tried(unit_ref=lone, path=f"{notes}/No name.md")
        change(side, "CREATE TABLE kept AS SELECT * FROM graph_nodes WHERE anchor = 'once'")
        change(side, "DELETE FROM graph_nodes WHERE anchor = 'once'")
        assert (await unit(once, "stale"))["warnings"][0]["reasons"] == {"missing_graph_row": 1}
        silence(side, 301)
        await side.left("replaced", unit_ref=once)

    run(side, scenario)


def test_a_category_and_a_kind_choose_the_units(side):
    notes, base = side.notes, side.base
    pages = {
        f"{notes}/Yarrow.md": page(
            311, "Yarrow", "[[Sorrel]]\n\n## Observations\n" + "".join(f"- [finding] Leaf {at} is 50% dry ^y{at}\n" for at in (3, 1, 4, 2))
            + "- [finding, risk] It spreads_fast in É木 beds ^both\n- [Odd  Sort] It leans\n\n## Risk\nid: rot\n\nThe root ROTS.\n\n"
            "## Decision\nid: cut\ncategory: risk\n\nCut it.\n" + related("supports [[Sorrel]]")),
        f"{notes}/Sorrel.md": page(312, "Sorrel", "\n## Observations\n- [question] Does it seed ^seed\n"),
        f"{notes}/Bare.md": page(313, "Bare", "No unit."),
    }

    async def scenario():
        await side.fill(pages)
        yarrow = f"{notes}/Yarrow.md"

        async def seeds(path=yarrow, **args) -> int:
            found = await side.around(path, **args)
            assert "unit_status" not in found
            return len(found["seeds"])

        assert await seeds(categories=["finding"]) == 5
        assert await seeds(categories=["risk"]) >= 2, "a unit's second category counts too"
        for name in (" Finding: ", "RISK", "Risks", "odd sort", "Odd  Sort", "decision", "no such", ":"):
            await seeds(categories=[name])
            await seeds(kinds=[name])
        assert await seeds(kinds=["risk"]) == 1 and await seeds(kinds=["observation"]) == 6
        assert await seeds(kinds=["observation"], categories=["risk", "decision"]) == 1
        assert await seeds(categories=["finding"], kinds=["risk"]) == 0
        for text, count in (("leaf", 4), ("50%", 4), ("spreads_fast", 1), ("s_reads", 1), ("%", 5), ("é木", None), ("É木", 1), ("zz", 0), ("", 5)):
            found = await seeds(categories=["finding"], query=text)
            assert count is None or found == count, (text, found)
        assert await seeds(categories=["finding"], max_nodes=3, depth=2) == 3
        capped = await side.around(yarrow, categories=["finding"], max_nodes=4)
        assert "seed nodes capped at 4" in capped["truncation"]
        assert "seed nodes capped at 5" not in (await side.around(yarrow, categories=["finding"], max_nodes=5))["truncation"]
        assert await seeds(f"{notes}/Bare.md", categories=["finding"]) == 0
        # Without a page the units of the whole vault answer.
        for args in ({}, {"max_nodes": 1}, {"query": "Leaf"}, {"categories": ["question"]}, {"categories": ["finding", "question"]}):
            assert (await side.around(**{"categories": ["finding"], **args}))["seeds"]
        assert (await side.around(categories=["no such"]))["seeds"] == []
        await side.left("args_unported", yarrow, categories=["finding"], query="a\0b")
        await side.left("args_unported", yarrow, categories="finding")
        # The vault's own words name categories and kinds too.
        await side.fill(overlay(side, "semantic-language-registry.yaml", {
            "schema_version": 1,
            "categories": {"sprout": {"description": "It grew.", "aliases": ["shoot"]}}, "kinds": BED}))
        await side.fill({f"{base}Notes/Insights/Tansy.md": page(
            314, "Tansy", "\n## Observations\n- [shoot] It came up ^up\n- [sprout] And more\n\n## Border\n- id: edge\n\nBy the wall.\n")})
        tansy = f"{base}Notes/Insights/Tansy.md"
        assert await seeds(tansy, categories=["shoot"]) == 2 and await seeds(tansy, kinds=["plot"]) == 1
        for name in ("Shoot", "sprout", "plot", "bed", "Border"):
            await seeds(tansy, categories=[name])
            await seeds(tansy, kinds=[name])

    run(side, scenario)


def test_what_the_engine_may_not_answer_goes_back(side):
    notes = side.notes
    pages = {f"{notes}/Plumb.md": page(81, "Plumb", "[[Level]]\n\n## Observations\n- [finding] It hangs true ^true"),
             f"{notes}/Level.md": page(82, "Level", "[[Plumb]]")}

    async def scenario():
        await side.fill(pages)
        plumb = f"{notes}/Plumb.md"
        whole = await side.around(plumb, depth=2)
        assert len(whole["nodes"]) == 3
        # A page wins over the text beside it, and an argument at its default asks for nothing.
        assert await side.around(plumb, depth=2, query="level", purpose=None, registry_scope=None) == whole
        for args in ({"query": "plumb"}, {"kinds": None, "query": "plumb"}, {"categories": [], "kinds": [], "query": "plumb"}):
            await side.left("args_unported_query", **args)
        await side.left("not_ported")
        await side.left("args_unported_purpose", plumb, purpose="audit")
        await side.left("args_unported_registry_scope", plumb, registry_scope="public")
        for args in ({"target": plumb}, {"depth": "2"}, {"relation_types": "supports"}, {"node_types": [1]}, {"max_nodes": None}):
            await side.left("args_unported", plumb, **args)
        for name in ("No such page", f"{notes}/No such page.md", f"evermatter://memory/{page_id(999)}"):
            await side.left("name_unresolved", name)

        def given(part: str, **values):
            return {"state": lambda held: {**(state := side.state(held)), part: {**state[part], **values}}}

        await side.left("not_owner", plumb, frame={"principal": lambda sent: {**sent, "is_owner": False}})
        await side.left("registry_skew", plumb, frame=given("graph_context", overlays=[]))
        await side.left("registry_skew", plumb, frame=given("graph_context", units=None))
        torn = await side.ask({"path": plumb}, **given("graph_context", rows=None))
        assert (torn.status, torn.reason) == ("error", "bad_frame")

        for sql, back, reason in (
            ("UPDATE graph_nodes SET source_hash = 'x' || source_hash WHERE kind <> 'file'",
             "UPDATE graph_nodes SET source_hash = substr(source_hash, 2) WHERE kind <> 'file'", "units_behind"),
            ("UPDATE graph_nodes SET metadata = replace(metadata, '\"parser_version\": ', '\"parser_version\": 9') WHERE kind <> 'file'",
             "UPDATE graph_nodes SET metadata = replace(metadata, '\"parser_version\": 9', '\"parser_version\": ') WHERE kind <> 'file'",
             "units_behind"),
            (f"UPDATE graph_nodes SET source_hash = 'x' || source_hash WHERE kind = 'file' AND path = '{notes}/Level.md'",
             f"UPDATE graph_nodes SET source_hash = substr(source_hash, 2) WHERE kind = 'file' AND path = '{notes}/Level.md'", "graph_behind"),
        ):
            change(side, sql)
            await side.left(reason, plumb, depth=2)
            change(side, back)
            await side.around(plumb, depth=2)
        # A link that the store holds beside the pages, when the walk meets it.
        change(side, "UPDATE graph_edges SET metadata = json_set(metadata, '$.stored_relationship', 'edge-1') WHERE source_path = ?", plumb)
        await side.left("unit_links", plumb)
        await side.around(plumb, depth=0)
        fail_derivation(side, f"{notes}/Level.md")
        await side.left("derivation_behind", plumb)

    run(side, scenario)


def test_a_relation_that_ended_is_history_and_still_leads_on(side):
    notes = side.notes
    ends = {
        "Awning": "- until: 2021-06-01\n", "Bollard": "", "Capstan": "- until: 2999-01-01\n",
        "Derrick": "- until: 2021-06-30\n- until_precision: month\n", "Easel": "- until: 2999-12-31\n- until_precision: year\n",
    }
    pages = {
        f"{notes}/Wharf.md": page(201, "Wharf", "\n\n".join(
            f"## Decision\n- id: {name.lower()}\n- as_of: 2020-01-01\n{until}- relations: depends_on: [[{name}]]\n\nIt holds the {name}."
            for name, until in ends.items())),
        **{f"{notes}/{name}.md": page(202 + at, name, f"See [[{name} log]].") for at, name in enumerate(ends)},
        **{f"{notes}/{name} log.md": page(210 + at, f"{name} log", "What it held.") for at, name in enumerate(ends)},
    }

    async def scenario():
        await side.fill(pages)
        # Between the wharf and the page that a decision names stands the decision.
        graph = await side.around(f"{notes}/Wharf.md", depth=3)
        history = {name: {edge["metadata"].get("history", False) for edge in graph["edges"]
                          if edge["relation_type"] == "depends_on" and edge["dst_key"] == f"file:{notes}/{name}.md"} for name in ends}
        assert history == {name: {name in ("Awning", "Derrick")} for name in ends}, history
        reached = {"Wharf", *ends, *(f"{name} log" for name in ends)}
        assert titles(graph) == reached, "the walk goes on from the end of an ended relation"

    run(side, scenario)


def test_each_page_that_a_reply_tells_of_has_a_record(side):
    """The door decides on each of them once more, and takes the whole reply back when one may not leave."""
    notes = side.notes
    pages = {
        f"{notes}/Gauge.md": page(91, "Gauge", "[[Caliper]] [[Nowhere]]" + related("made_up [[Square]]", "contradicts [[Scribe]]")),
        **{f"{notes}/{name}.md": page(92 + at, name, "It measures.") for at, name in enumerate(("Caliper", "Square", "Scribe"))},
    }

    async def scenario():
        await side.fill(pages)
        args = {"path": f"{notes}/Gauge.md", "relation_types": ["supports"], "max_nodes": 1}
        reply = await side.ask(args)
        oracle = await side.equal(args, reply)
        assert oracle["edges"] == [] and oracle["excluded"]["profile"] and oracle["excluded"]["unregistered"]
        assert {record["path"] for record in reply.records} == set(pages), "a page that is only counted has a record too"

    run(side, scenario)


def test_the_walk_counts_an_edge_before_it_asks_for_its_relation(side):
    """What rests on a page: the plain links around it use up what the walk may look at, and a dependency is not found."""
    notes = side.notes
    rests = [f"Beam {at}" for at in range(4)]
    pages = {
        **overlay(side, "traversal-profiles.yaml", {"schema_version": 1, "profiles": {"rests": {
            "extends": "decision", "direction": "incoming", "remove_families": ["implementation", "use", "mitigation", "resolution"]}}}),
        f"{notes}/Footing.md": page(400, "Footing", "It carries." + related("depends_on [[Bedrock]]")),
        **{f"{notes}/{name}.md": page(401 + at, name, related("depends_on [[Footing]]")) for at, name in enumerate(rests)},
    }

    async def scenario():
        await side.fill(pages)
        asked = {"path": f"{notes}/Footing.md", "traversal_profile": "rests", "max_nodes": 5, "max_edges": 5}
        assert titles(await side.around(**asked)) == {"Footing", *rests}
        await side.fill({f"{notes}/Plain {at}.md": page(410 + at, f"Plain {at}", "See [[Footing]].") for at in range(120)})
        graph = await side.around(**asked)
        assert "edge inspection capped at 40 records" in graph["truncation"]
        assert titles(graph) < {"Footing", *rests}, "links that nobody asked for hide a page that rests on this one"

    run(side, scenario)
