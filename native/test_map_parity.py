"""Compare the owner's viewer map from the built read engine with Python's, on one state of the store.

Python is the oracle: ``viewer_map.op_viewer_map`` answers on the same vault at a fixed moment. Each case names what it
expects, either that both give the same bytes or the refusal by which the engine leaves the case to Python.

Run it as ``test_search_parity``: ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_map_parity.py``.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from difflib import unified_diff
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_hunt import LAYOUTS, Side  # noqa: E402
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    init,
    read_door_names,
    read_engine_client,
    read_engine_map_state,
    read_engine_search_state,
    viewer_map,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.vault_store import derivation, rederive  # noqa: E402
from evermatter.vocabulary import instances  # noqa: E402

pytestmark = pytest.mark.timeout(400)

MOMENT = datetime.fromisoformat("2026-12-21T16:16:46.123456+00:00")


class Fixed(datetime):
    """The clock at which both sides take the request."""

    @classmethod
    def now(cls, tz=None):
        return MOMENT.astimezone(tz)


class MapSide(Side):
    """The vault and the two sides that map it. It counts what the engine served."""

    served = 0

    def oracle(self, args: dict) -> dict:
        return viewer_map.op_viewer_map(self.root, **args)

    def request(self, args: dict, *, frame=None, **state) -> read_engine_client.EngineReply:
        """Ask the engine as the door will. ``state`` replaces members of ``state.map``, and ``frame`` changes the rest."""
        asked = owner_frame(self.root)
        asked["state"]["search"] = read_engine_search_state.search_frame_state(self.root)
        asked["state"]["map"] = {**read_engine_map_state.map_frame_state(self.root), **state}
        if frame is not None:
            frame(asked)
        return self.engine.request("map", args, **asked)

    async def same(self, shape: str, **args) -> dict:
        """The reply that both sides give for this call, in the same bytes."""
        def both():
            # The service can commit between the two calls, so Python answers on each side of the engine.
            for _attempt in range(20):
                before = self.oracle(args)
                reply = self.request(args)
                if before == self.oracle(args):
                    return before, reply
            raise AssertionError(f"{shape}: the store kept changing")

        oracle, reply = await asyncio.to_thread(both)
        assert (reply.status, reply.reason) == ("served", None), (shape, oracle)
        theirs, ours = (json.dumps(side, indent=1, ensure_ascii=False).splitlines() for side in (oracle, reply.reply))
        difference = "\n".join(unified_diff(theirs, ours, "python", "engine", n=2, lineterm=""))
        assert not difference, f"{shape}\n{difference}"
        assert not read_door_names.unrecorded("viewer_map", args, reply.reply, reply.records), shape
        # The door releases by its record each page that the reply names or counts.
        released = [record["path"] for record in reply.records]
        assert {node["path"] for node in oracle["nodes"]} <= set(released), shape
        assert len(set(released)) == len(released) == oracle["counts"]["observed_nodes"], shape
        self.served += 1
        return oracle

    async def refused(self, reason: str, args: dict | None = None, **changes) -> None:
        reply = await asyncio.to_thread(lambda: self.request(args or {}, **changes))
        assert (reply.status, reply.reason) == ("not_served", reason)

    async def fill(self, pages: dict[str, str]) -> None:
        """Write these pages into the folder of the insights."""
        await self.write({f"{self.folder}/{name}": text for name, text in pages.items()})

    async def clear(self) -> None:
        """Take the pages that a new vault starts with from the graph, so that a case holds its own pages alone."""
        await settled(self.root, [])
        await self.execute("DELETE FROM graph_nodes")
        await self.execute("DELETE FROM graph_edges")

    async def execute(self, statement: str, *values) -> None:
        """Change the store beside every writer, for a state that no writer leaves for long."""
        def run():
            with closing(sqlite3.connect(connection.store_path(self.root), timeout=30)) as store, store:
                store.execute(statement, values)
        await asyncio.to_thread(run)


@pytest.fixture(params=sorted(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault of each layout with the engine open on it."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setattr(viewer_map, "datetime", Fixed)
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield MapSide(root, engine_client, tmp_path / "queries.jsonl", LAYOUTS[request.param])


def on(side: MapSide, scenario) -> None:
    """Run the scenario beside the service. A test that compared nothing fails."""
    async def run():
        async with serving() as client:
            await scenario(client)
    asyncio.run(run())
    assert side.served > 0


def test_an_empty_vault_has_an_empty_map(side):
    async def scenario(_client):
        await side.clear()
        reply = await side.same("no page")
        assert reply["nodes"] == [] and reply["state"] == "complete"
        assert list(reply["snapshot"]) == ["generation", "instance", "schema_version"]
        await side.same("no page and no drawing", max_nodes=1, max_edges=0)

    on(side, scenario)


def page(title: str, body: str = "", **front) -> str:
    """A page's text. The body goes below the heading."""
    lines = "".join(f"{key}: {value}\n" for key, value in {"type": "insight", **front}.items())
    return f"---\n{lines}---\n# {title}\n\n{body}\n"


def test_the_pages_of_a_vault_without_edges(side):
    """Which pages count, what each says of itself, and which of them are too much work for their edges to count."""
    async def scenario(_client):
        await side.clear()
        pages = {
            "Plane.md": page("A plane for soft wood", created="2026-09-01", updated="'2026-10-01'",
                             exomem_id="12345678-1234-4234-8234-123456789012"),
            "Untitled saw.md": "No front matter and no heading.\n",
            "Žaga — 鋸.md": page("鋸" * 250),
            "Odd kind.md": page("Odd kind", type="workbench-jig"),
            "No kind.md": "---\ntags: [oak]\n---\n# No kind\n",
        }
        await side.fill(pages)
        whole = await side.same("each kind of page")
        named = {Path(node["path"]).name: node for node in whole["nodes"]}
        assert set(named) == set(pages) and whole["ranking_complete"]
        assert named["Žaga — 鋸.md"]["title"] == "鋸" * 240
        assert named["Odd kind.md"]["page_type"] == "workbench-jig" and named["Plane.md"]["memory_ref"]
        assert named["Untitled saw.md"]["page_type"] is None

        # A letter of three bytes stands at the bound of the bytes: 65,536 counts still and 65,539 no more.
        front = len(page("Long", "").encode())
        for letters, over in ((0, False), (1, True)):
            body = "a" * (65_536 - front - 3) + "鋸" * (1 + letters)
            await side.fill({"Long.md": page("Long", body)})
            reply = await side.same(f"a page at the bound of its bytes and {letters} letters past it")
            reasons = [cut["reason"] for cut in reply["truncation"]]
            assert reasons == (["source_work_limit"] if over else []), reasons

    on(side, scenario)


def linked(title: str, *relations: str, **front) -> str:
    """A page that states these relations, each a line such as ``supports [[Plane]]``."""
    return page(title, "## Relations\n" + "".join(f"- {line}\n" for line in relations), **front)


def count(reply: dict, name: str) -> dict:
    """The node of the page with this file name."""
    [node] = [node for node in reply["nodes"] if Path(node["path"]).stem == name]
    return node


def cuts(reply: dict) -> list[tuple]:
    return [(cut["stage"], cut["reason"], cut["limit"]) for cut in reply["truncation"]]


def test_the_shapes_of_a_graph(side):
    """A star, a ring, two groups, equal ranks, and what is drawn of them at each bound of the call."""
    async def scenario(_client):
        await side.clear()
        await side.fill({
            # The star. Its leaves are equal, and so are the pages of the ring.
            "Vise.md": page("Vise"),
            **{f"{leaf}.md": linked(leaf, "supports [[Vise]]") for leaf in ("Rasp", "Awl", "Mallet", "Chisel")},
            "Zinnia.md": linked("Zinnia", "refines [[Moss]]"),
            "Moss.md": linked("Moss", "refines [[Aster]]"),
            "Aster.md": linked("Aster", "refines [[Zinnia]]"),
            "Lone lamp.md": page("Lone lamp"),
        })
        whole = await side.same("a star, a ring and a page alone")
        assert whole["state"] == "complete" and cuts(whole) == []
        assert (whole["counts"]["eligible_nodes"], whole["counts"]["eligible_edges"]) == (9, 7)
        order = [Path(node["path"]).stem for node in whole["nodes"]]
        assert order == ["Vise", "Aster", "Moss", "Zinnia", "Awl", "Chisel", "Lone lamp", "Mallet", "Rasp"]
        assert [node["incoming_edges"] for node in whole["nodes"]] == [4, 1, 1, 1, 0, 0, 0, 0, 0]
        assert [entry["definition_key"] for entry in whole["vocabulary"]] == ["refines", "supports"]

        few = await side.same("more pages than are drawn", max_nodes=3)
        assert cuts(few) == [("output_nodes", "drawing_limit", 3), ("output_edges", "endpoints_not_drawn", None)]
        assert few["counts"]["eligible_nodes"] == 9 and few["counts"]["drawn_edges"] == 1
        assert [entry["definition_key"] for entry in few["vocabulary"]] == ["refines"]
        thin = await side.same("more edges than are drawn", max_edges=2)
        assert cuts(thin) == [("output_edges", "drawing_limit", 2)] and thin["counts"]["drawn_edges"] == 2
        bare = await side.same("no edge is drawn", max_edges=0)
        assert cuts(bare) == [("output_edges", "drawing_limit", 0)] and bare["vocabulary"] == []
        alone = await side.same("one page, whose edges have no other end", max_nodes=1, max_edges=0)
        assert cuts(alone)[1] == ("output_edges", "endpoints_not_drawn", None)
        exact = await side.same("just as many edges as are drawn", max_edges=7)
        assert cuts(exact) == []
        await side.same("a call past the limits", max_nodes=5000, max_edges=5000)
        await side.same("a call below the limits", max_nodes=-1, max_edges=-1)

    on(side, scenario)


def test_which_edges_count(side):
    """An edge to its own page, one that is written twice, two relations of one pair, and targets that are no page."""
    async def scenario(_client):
        await side.clear()
        await side.fill({
            "Plane.md": page("Plane"),
            "Bench.md": page("Bench", "## Observations\n- [finding] The bench stands level ^level\n"),
            "Itself.md": linked("Itself", "supports [[Itself]]", "supports [[Plane]]"),
            "Twice.md": linked("Twice", "supports [[Plane]]", "supports [[Plane]]"),
            "Pair.md": linked("Pair", "supports [[Plane]]", "contradicts [[Plane]]") + "\nSee also [[Plane]].\n",
            "Missing.md": linked("Missing", "supports [[No such tool]]", "refines [[Bench]]"),
            "Unknown.md": linked("Unknown", "vault.cools [[Plane]]", "cools: [[Plane]]", "cools [[Plane]]"),
            "Spaced.md": page("Spaced", "- core.refines [[Plane]]\n- core.refines: [[Bench]]\n- refines [[Bench]]\n"),
            "Claimed.md": page("Claimed", "## Claim\n- id: flat\n- relations: supports: [[Plane]]\n\nThe sole is flat.\n\n"
                               "- refines: [[Bench]]\n"),
            "Fragment.md": linked("Fragment", "supports [[Bench#level]]", "supports [[Bench#no such part]]"),
            "Sourced.md": page("Sourced", sources='["[[Plane]]"]', supersedes='"[[Bench]]"'),
        })
        whole = await side.same("each kind of edge")
        # Every way of writing an edge gave one, so that the comparison holds them.
        authors = {Path(edge["source_path"]).stem for edge in whole["edges"]}
        assert {"Itself", "Twice", "Pair", "Missing", "Claimed", "Fragment", "Sourced"} <= authors, whole["edges"]
        # A word that the registry does not know is no relation. The link beside it stays a plain one.
        assert {edge["relation_type"] for edge in whole["edges"] if edge["source_path"].endswith("/Unknown.md")} == {"links_to"}
        assert all(edge["src_key"] != edge["dst_key"] for edge in whole["edges"])
        assert len({edge["relation_type"] for edge in whole["edges"] if edge["source_path"].endswith("/Pair.md")}) > 1
        assert not any("No such tool" in node["path"] for node in whole["nodes"])
        assert count(whole, "Itself")["incoming_edges"] == 0
        await side.same("each kind of edge, few drawn", max_nodes=4, max_edges=3)

    on(side, scenario)


def test_a_replaced_page_is_left_out_with_its_edges(side):
    """A Source in the middle of a chain. After its correction neither its edges nor those that reach it count."""
    async def scenario(client):
        await side.begin(client)
        await side.fill({"Last cut.md": page("Last cut", status="superseded", superseded_by='"[[Bevel]]"'),
                         "Bevel.md": page("Bevel")})
        source = {"title": "Middle cut", "source_kind": "session",
                  "content": f"The angle is ten degrees. See [[{side.folder}/Last cut]].\n"}
        first = await call(client, "save_source", source)
        link = f"[[{first['path'].removesuffix('.md')}]]"
        await side.fill({"First cut.md": linked("First cut", f"supports {link}")})
        await settled(side.root, [first["path"]])
        whole = await side.same("before the correction")
        chain = {Path(edge["source_path"]).stem for edge in whole["edges"]}
        assert "First cut" in chain and any(edge["source_path"] == first["path"] for edge in whole["edges"]), whole["edges"]
        # A page that only says itself that it is replaced still counts.
        reached = count(whole, "Last cut")["incoming_edges"]
        assert reached > 0

        old = await call(client, "read_page", {"page": first["path"]})
        second = await call(client, "save_source", {
            "title": "Middle cut again", "source_kind": "session", "content": "The angle is twelve degrees.",
            "options": {"correction": {"supersedes": old["ref"], "expected_hash": old["content_hash"],
                                       "reason": "It was twelve."}}})
        await settled(side.root, [first["path"], second["path"]])
        left = await side.same("after the correction")
        paths = {node["path"] for node in left["nodes"]}
        assert first["path"] not in paths and second["path"] in paths
        assert count(left, "Last cut")["incoming_edges"] < reached
        assert not any(first["path"] in edge["src_key"] + edge["dst_key"] for edge in left["edges"])

    on(side, scenario)


REGISTRY = """schema_version: 1
extensions:
  vault.shelters:
    parent: supports
    description: A tool that keeps another one dry — 鋸.
  vault.airs:
    parent: relates_to
    description: Dries a page's wood.
"""


def test_a_vault_names_relations_and_types_of_its_own(side):
    """A relation counts as soon as the vault's own registry knows it, and the page's type is shown as it is written."""
    async def scenario(_client):
        await side.clear()
        await side.fill({
            "Shed.md": linked("Shed", "vault.shelters [[Plank]]", "vault.warms [[Plank]]", type="workbench-jig"),
            "Plank.md": linked("Plank", "vault.airs [[Shed]]", "supports [[Shed]]", type="insight"),
        })
        before = await side.same("relations that no registry knows")
        assert [entry["definition_key"] for entry in before["vocabulary"]] == ["supports"]
        overlay = read_engine_search_state._overlays(side.root)
        path = next(entry["path"] for entry in overlay if entry["path"].endswith("/relation-registry.yaml"))
        await side.write({path: REGISTRY})
        after = await side.same("relations of the vault's own registry")
        # The new registry makes the generated pages anew, and those link to one another.
        assert [(entry["instance"], entry["definition_key"]) for entry in after["vocabulary"]] == [
            ("core", "links_to"), ("core", "supports"), ("public", "vault.airs"), ("public", "vault.shelters")]
        assert count(after, "Shed")["page_type"] == "workbench-jig"

    on(side, scenario)


def test_the_limits_of_the_reading_cut_the_map(side, monkeypatch):
    """A limit on the pages or edges that are read stops at the same place on both sides, and no total is known then."""
    async def scenario(_client):
        await side.clear()
        await side.fill({
            "Oak.md": page("Oak"),
            **{f"{name}.md": linked(name, "supports [[Oak]]", "refines [[Oak]]") for name in ("Ash", "Elm", "Yew")},
        })
        for name, value, stop in (
            ("PAGES", "3", ("inspection_pages", "work_limit", 3)),
            ("PAGES", "4", None),
            ("EDGES", "2", ("inspection_edges", "work_limit", 2)),
            ("EDGES", "6", None),
            ("EDGES", "many", None),
            ("EDGES", "nan", None),
            ("PAGES", "0", None),
        ):
            with monkeypatch.context() as limited:
                limited.setenv(f"EVERMATTER_VIEWER_MAP_MAX_INSPECTED_{name}", value)
                reply = await side.same(f"at most {value} {name}")
                assert cuts(reply) == ([stop] if stop else []), (name, value)
                if stop:
                    assert reply["state"] == "partial" and reply["counts"]["eligible_nodes"] is None
                    assert reply["nodes"][0]["incoming_edges"] is None
                    await side.same(f"at most {value} {name}, one drawn", max_nodes=1, max_edges=1)
        # A page that is too long is still drawn, and no edge at either of its sides counts.
        await side.fill({"Fir.md": linked("Fir", "supports [[Oak]]") + "Needles.\n" * 200,
                         "Ivy.md": linked("Ivy", "supports [[Fir]]")})
        with monkeypatch.context() as limited:
            limited.setattr(viewer_map, "_SOURCE_BYTES", 1000)
            reply = await side.same("one page too long")
            assert cuts(reply) == [("inspection_edges", "source_work_limit", 1000)]
            assert count(reply, "Fir") and reply["counts"]["observed_edges"] == 6
        for limit, reason in (("_SOURCE_BYTES", "source_work_limit"), ("_SUMMARY_BYTES", "summary_work_limit"),
                              ("_PREPARATION_BYTES", "preparation_work_limit")):
            with monkeypatch.context() as limited:
                limited.setattr(viewer_map, limit, 10)
                assert [cut[1] for cut in cuts(await side.same(limit))] == [reason]

    on(side, scenario)


def test_what_the_engine_leaves_to_python(side, monkeypatch):
    """Each refusal by its name. The same call is served before, so nothing else refuses it."""
    async def scenario(client):
        await side.begin(client)
        await side.fill({"Lathe.md": linked("Lathe", "supports [[Spindle]]"), "Spindle.md": page("Spindle")})
        await side.same("the vault that the refusals are asked of")

        def guest(frame):
            frame["principal"]["is_owner"] = False

        def late(frame):
            frame.update(budget_ms=600, guard_reserve_ms=100)

        def skewed(frame):
            frame["state"]["search"]["overlays"] = []

        await side.refused("not_owner", frame=guest)
        await side.refused("governance", {"purpose": "an audit of the shop"})
        await side.refused("governance", whole=False)
        await side.refused("deadline", frame=late)
        await side.refused("registry_skew", frame=skewed)
        with monkeypatch.context() as assigned:
            # A host that gives some pages a vocabulary of their own.
            assigned.setattr(instances, "configuration", lambda _root: {"private": {}})
            assert read_engine_map_state._relations(side.root) is None
        await side.refused("registry_skew", relations=None)
        await side.refused("args_unported", {"depth": 1})
        broken = await asyncio.to_thread(lambda: side.request({}, limits={}))
        assert (broken.status, broken.reason) == ("error", "bad_frame")

        # The first collection can come after the worker looked, and its pages are released one by one.
        await side.execute(
            "INSERT INTO collections(collection_id, type_name, type_version, manifest_path, source_path, layout, "
            "manifest_version, generation, audit_reader_version, created_txn, updated_txn) "
            "VALUES ('c', 'c', 1, 'c.md', 'd.md', 'markdown-items', 1, 1, 1, 1, 1)")
        assert (await asyncio.to_thread(read_engine_map_state.map_frame_state, side.root))["whole"] is False
        await side.refused("governance", whole=True)
        await side.execute("DELETE FROM collections")

        # The rows of another parser stay until its pass is over.
        stamp = "UPDATE store_meta SET value = ? WHERE key = ?"
        parser = owner_frame(side.root)["state"]["read"]["store"]["parser_version"]
        await side.execute(stamp, str(parser - 1), rederive.PARSER_VERSION)
        assert "notice" in await asyncio.to_thread(side.oracle, {})
        await side.refused("rows_outdated")
        await side.execute(stamp, str(parser), rederive.PARSER_VERSION)
        await side.same("the parser's pass is over")

        # A page saved a moment ago has no edge yet.
        with monkeypatch.context() as parked:
            parked.setattr(derivation, "drain", lambda *_a, **_k: None)
            await call(client, "create_note", {
                "title": "Fresh spindle", "content": "Turned today.\n\n## Observations\n- [finding] It runs true",
                "type": "insight", "unlinked_reason": "standalone",
            })
            await side.refused("derivation_behind")

    on(side, scenario)


def test_a_relationship_that_the_store_keeps(side):
    """A relation that a tool records in the store and not in the page's text. One to a part of a page goes to Python."""
    async def scenario(client):
        await side.begin(client)
        await side.fill({"Router.md": page("Router", "## Observations\n- [finding] The router hums\n",
                                          exomem_id="11111111-1111-4111-8111-111111111111"),
                         "Collet.md": page("Collet", "## Observations\n- [finding] The collet is worn ^worn\n",
                                          exomem_id="22222222-2222-4222-8222-222222222222")})
        router = f"{side.folder}/Router.md"

        async def observe(content: str, kind: str, target: str) -> None:
            await side.on_store(lambda: commands.op_observe_memory(
                side.root, path=router, operation="add", category="finding", content=content,
                relations=[{"kind": kind, "target": target}]))
            await settled(side.root, [router])

        await observe("A new collet runs true.", "supports", f"[[{side.folder}/Collet]]")
        whole = await side.same("a relationship to a page")
        assert ("Router", "supports") in {(Path(edge["source_path"]).stem, edge["relation_type"]) for edge in whole["edges"]}
        await observe("The worn collet shakes.", "refines", f"[[{side.folder}/Collet#worn]]")
        await side.refused("page_unported")

    on(side, scenario)


def test_pages_that_are_filed_beside_the_others(side):
    """The parts of a long text are no pages of the map, and a page that the store does not own goes to Python."""
    async def scenario(client):
        await side.begin(client)
        above = side.folder
        await side.write({
            f"{above}/Lathe manual.md": page("Lathe manual"),
            f"{above}/.Lathe manual.parts/part-02.md": page("Second part", f"See [[{above}/Lathe manual]]."),
            f"{above}/Lathe manual.parts/part-02.md": page("Only named so", f"See [[{above}/Lathe manual]]."),
        })
        await side.execute("UPDATE graph_nodes SET title = NULL WHERE path = ?", f"{above}/Lathe manual.md")
        whole = await side.same("the parts of a text")
        titles = [node["title"] for node in whole["nodes"]]
        assert "Second part" not in titles and "Only named so" in titles and "" in titles

        await side.execute("UPDATE graph_nodes SET title = ? WHERE path = ?",
                           "A <!-- evermatter-origin: x --> <!-- exomem-origin: y --> z", f"{above}/Lathe manual.md")
        await side.refused("page_unported")
        await side.execute("UPDATE graph_nodes SET title = 'Lathe manual' WHERE path = ?", f"{above}/Lathe manual.md")
        await side.same("a plain title again")
        await side.execute("UPDATE graph_nodes SET path = path || 'x' WHERE path = ?", f"{above}/Lathe manual.md")
        await side.refused("page_unported")

    on(side, scenario)
