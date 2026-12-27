"""Suggest links and prepare a note through Python and through the built read engine, and compare the replies.

The oracle is the Python function behind each operation, called on the same vault at the same store revision. The
vault, the frame and the tiny encoder are those of the search's own parity tests. A shape that the engine leaves to
Python is named with its reason, so that a new refusal shows here.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_suggest_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import json
import math
import sqlite3
import sys
from contextlib import closing
from difflib import unified_diff
from pathlib import Path

import pytest
from _public_call import public_call

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_connect_parity import fail_derivation  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    store_vault,
)
from test_search_parity import PAGES, serving, settled  # noqa: E402
from test_vector_search_parity import embedded, install_encoder, warmed  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    corpus_aware,
    find,
    init,
    kbdir,
    read_door_names,
    read_engine_client,
    read_engine_search_state,
    read_engine_suggest_state,
    readiness,
    recall_migration,
    source_corrections,
    source_coverage,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.governance import lifecycle, policy  # noqa: E402

pytestmark = pytest.mark.timeout(400)

LINKS = "suggest-links"
NOTES, SOURCES = "Notes/Insights", "Sources/Sessions"


@pytest.fixture(params=[True, False], ids=["nested", "root"])
def vault_root(request, tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    """A store-mode vault, with a managed folder and without one."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if request.param else kbdir.Layout.ROOT)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        assert bool(kbdir.managed_join("")) is request.param
        yield root


def page(title: str, body: str, at: int | None = None, **front) -> str:
    """A page's text, with an id of its own when `at` numbers it."""
    fields = {"type": "insight", "title": title, "updated": "2025-02-04", **front}
    if at is not None:
        fields["exomem_id"] = f"00000000-0000-4000-8000-{at:012d}"
    head = "".join(f"{key}: {json.dumps(value)}\n" for key, value in fields.items() if value is not None)
    return f"---\n{head}---\n\n{body}"


def source(title: str, captured: str, at: int, kind: object = "session", **front) -> str:
    body = f"# {title}\n\nCopied from a desk.\n\n## Capture\n\n{captured}\n"
    return page(title, body, at, type="source", source_type=kind, **front)


def written() -> dict[str, str]:
    """The vault's pages by their path below the managed folder."""
    note = f"{kbdir.managed_join(NOTES)}/"
    pages = {
        f"{NOTES}/Kelp harbor.md": page("Kelp harbor", "# Kelp harbor\n\nKelp grows on the harbor wall at low tide.\n", 1),
        f"{NOTES}/Harbor tide.md": page(
            "Harbor tide", "# Harbor tide\n\nThe tide fills the harbor. Kelp drifts by the stone wall.\n\n"
            f"See [[{note}Kelp harbor]] and [[Wall survey#Stone rows|the survey]].\n", 2),
        f"{NOTES}/Wall survey.md": page(
            "Wall survey", "# Wall survey\n\nThe stone wall of the harbor was measured.\n\n[[Harbor tide]] "
            f"`[[{note}first/Wall survey first]]`\n\n```\n[[{note}second/Wall survey second]]\n```\n\n[[No such page]] [[Notes/Insights/]] [[#Stone rows]]\n", 3),
        f"{NOTES}/Tide hub.md": page("Tide hub", "# Tide hub\n\nThe tide table of the harbor. Kelp too.\n", 4),
        f"{NOTES}/Kelp tally.md": page("Kelp tally", "# Kelp tally\n\nKelp was counted.\n", 5, status="draft"),
        f"{NOTES}/Untyped kelp.md": page("Untyped kelp", "# Untyped kelp\n\nKelp by the harbor.\n", 6, type=None),
        f"{NOTES}/Blank.md": page(None, "", 7),
        f"{NOTES}/No header.md": "# No header\n\nA kelp page without a header. The harbor again.\n",
        f"{NOTES}/Caf\u00e9 quay.md": page("Caf\u00e9 quay", "# Caf\u00e9 quay\n\nThe caf\u00e9 at the quay sells kelp.\n", 8),
        "Elsewhere/Kelp folder.md": page("Kelp folder", "# Kelp folder\n\nKelp harbor tide in another folder.\n", 9),
        # Nothing but their paths tells these two apart, and only the word `anchor` finds them.
        f"{NOTES}/one/Anchor.md": page("Anchor", "# Anchor\n\nAn anchor in the mud.\n"),
        f"{NOTES}/two/Anchor.md": page("Anchor", "# Anchor\n\nAn anchor in the mud.\n"),
    }
    for at in range(4):
        pages[f"{NOTES}/Tide log {at}.md"] = page(
            f"Tide log {at}", f"# Tide log {at}\n\nTide of day {at} at the harbor." + " Kelp." * at + "\n\n[[Tide hub]]\n", 20 + at)
    # Without vectors a page is found only when it holds most words of the question, so some pages repeat another's.
    for name, text in {
        "Kelp harbor": "Kelp grows on the harbor wall at low tide.",
        "Harbor tide": "The tide fills the harbor. Kelp drifts by the stone wall. See the Kelp harbor and Wall survey, the stones.",
        "Wall survey": "The stone wall of the harbor was measured. Harbor tide, tide hub, kelp census. No such page. Notes. Insights.",
        "Kelp talk": "Copied from a desk. Capture. Kelp was the talk of the harbor.",
    }.items():
        for turn in ("first", "second"):
            pages[f"{NOTES}/{turn}/{name} {turn}.md"] = page(f"{name} {turn}", f"# {name} {turn}\n\n{text}\n\n[[Tide hub]]\n")
    wide = "\u00e9" * 58
    captures = {
        "Kelp talk": ("Kelp was the talk of the harbor.", {"domain": "sea", "import_collection": "Desk",
                                                             "collection_path": "old//desk/./kelp.txt"}),
        "Fenced talk": (f"```text\nThe tide\u00a0turned {wide} \U0001f41a twice.\n~~~\n  ```\nThen it fell.", {"collection_path": "tide.txt"}),
        "Wall article": ("stones " * 90, {"kind": "article"}),
        "Long talk": ("\u00e9 " * 199 + "\U0001f41a\U0001f41a\U0001f41a and more", {"kind": "session"}),
        "Quiet talk": ("", {"kind": None}),
        "Counted talk": ("A kind that is no text.", {"kind": 7}),
        "Source: Marked talk": ("The title carries its mark.", {}),
        "Late talk": ("```\nonly a fence\n```", {"kind": "article", "domain": " "}),
    }
    for at, (title, (text, front)) in enumerate(captures.items(), 100):
        pages[f"{SOURCES}/{title.removeprefix('Source: ')}.md"] = source(title, text, at, **front)
    # Without the heading of a capture the page's own opening stands for it.
    pages[f"{SOURCES}/Bare talk.md"] = page("Bare talk", "# Bare talk\n\nNo heading above it.\n", 150, type="source")
    return pages


async def filled(client, root: Path, pages: dict[str, str]) -> None:
    # The first write through the service makes the index of pending writes, which the engine asks.
    for tool, args in PAGES:
        await call(client, tool, args)
    for path, text in pages.items():
        await asyncio.to_thread(save, root, kbdir.managed_join(path), text)
    if kbdir.managed_join(""):
        await asyncio.to_thread(save, root, "Reference/Kelp abroad.md",
                                page("Kelp abroad", "# Kelp abroad\n\nKelp harbor tide outside the managed folder.\n", 60))
    await settled(root, [kbdir.managed_join(path) for path in pages])


def engine_suggest(engine_client, root: Path, args: dict, **frame) -> read_engine_client.EngineReply:
    """Ask the engine as the door will. `frame` replaces members of the frame."""
    request = owner_frame(root)
    search = request["state"]["search"] = read_engine_search_state.search_frame_state(root)
    request["state"]["suggest"] = read_engine_suggest_state.suggest_frame_state(root)
    folder = Path(request["store"]["root"])
    for name in ((search["vectors"] or {}).get("sidecar", {}).get("file"), (search["images"] or {}).get("file")):
        if name and (folder / name).exists():
            request["store"]["files"][name] = read_engine_client.file_identity(folder / name)
    for name, change in frame.items():
        request[name] = change(request[name])
    return engine_client.request("suggest", args, **request)


def python_suggest(root: Path, args: dict):
    """Python's reply. It answers a search that fails with an empty list, which would compare nothing."""
    named = {key: value for key, value in args.items() if key != "operation"}
    failed, search = [], find.find

    def watched(*args, **kwargs):
        try:
            return search(*args, **kwargs)
        except Exception as error:
            failed.append(error)
            raise

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(find, "find", watched)
        ask = commands.op_suggest_links if "operation" in args else commands.op_propose_compilation
        reply = ask(root, **named)
    assert not failed, (args, failed)
    return reply


class Compared:
    """Asks both sides, and keeps which shapes the engine served."""

    def __init__(self, engine_client, root: Path) -> None:
        self.engine_client, self.root, self.served = engine_client, root, {}

    async def ask(self, shape: str, args: dict, reason: str | None = None):
        """Python's reply, which the engine gives too, or refuses for this `reason`."""
        oracle = await asyncio.to_thread(python_suggest, self.root, args)
        reply = await asyncio.to_thread(engine_suggest, self.engine_client, self.root, args)
        if reason is not None:
            assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), (shape, oracle)
            return oracle
        assert (reply.status, reply.reason) == ("served", None), (shape, oracle)
        # The order of the fields and the type of each value are part of the reply, so the texts are compared.
        ours, theirs = (json.dumps(side, indent=1).splitlines() for side in (reply.reply, oracle))
        difference = "\n".join(unified_diff(theirs, ours, "python", "engine", n=1, lineterm=""))
        assert not difference, f"{shape}\n{difference}"
        self.released(shape, args, oracle, reply)
        self.served[shape] = oracle
        return oracle

    def released(self, shape: str, args: dict, oracle, reply) -> None:
        """The door releases each page that the reply shows by its record."""
        command = "connect_memory" if "operation" in args else "compile_source"
        assert not read_door_names.unrecorded(command, args, reply.reply, reply.records), shape
        held = [(record["path"], json.loads(record["fragment"])) for record in reply.records]
        if isinstance(oracle, list):
            shown = [(item["path"], item) for item in oracle]
            assert held[-len(shown):] == shown if shown else True, shape
            assert len(held) == len(shown) + bool(args.get("path")), shape
        else:
            assert held == [*((path, path) for path in oracle["suggested_connections"]),
                            *((f"{item['path']}.md", item) for item in oracle["source_excerpts"])], shape
        with closing(sqlite3.connect(connection.store_path(self.root))) as store:
            for record in reply.records:
                row = store.execute("SELECT revision FROM store_pages WHERE path = ?", (record["path"],)).fetchone()
                assert row == (record["revision"],), (shape, record["path"])

    async def links(self, shape: str, reason: str | None = None, **args):
        return await self.ask(shape, {"operation": LINKS, **args}, reason)

    async def note(self, shape: str, *sources: str, reason: str | None = None, **args):
        return await self.ask(shape, {"sources": list(sources), **args}, reason)


def asker(engine) -> read_engine_client.ReadEngineClient:  # noqa: F811
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    return engine_client


def at(path: str) -> str:
    return kbdir.managed_join(path)


def note(name: str) -> str:
    return at(f"{NOTES}/{name}.md")


def capture(name: str) -> str:
    return at(f"{SOURCES}/{name}.md")


def paths(items: list[dict]) -> list[str]:
    return [item["path"] for item in items]


def test_the_engine_suggests_links_exactly_as_python_does(vault_root, engine):  # noqa: F811
    async def scenario():
        async with serving() as client:
            await filled(client, vault_root, written())
            compared = Compared(asker(engine), vault_root)
            draft = {"draft_title": "Kelp harbor tide"}

            linking = await compared.links("a page with links", path=note("Harbor tide"))
            assert linking and not {note("Harbor tide"), note("Kelp harbor"), note("Wall survey")} & set(paths(linking))
            coded = await compared.links("a page with links in code", path=note("Wall survey"))
            assert {note("first/Wall survey first"), note("second/Wall survey second")} <= set(paths(coded)), "code is no link"
            assert note("Harbor tide") not in paths(coded)
            alone = await compared.links("a page without links", path=note("Kelp harbor"))
            assert note("first/Kelp harbor first") in paths(alone) and note("Kelp harbor") not in paths(alone)
            for shape, name in {"without its folder": f"{NOTES}/Kelp harbor.md", "without its extension": note("Kelp harbor")[:-3],
                                "by its id": "evermatter://memory/00000000-0000-4000-8000-000000000001"}.items():
                assert await compared.links(f"a page {shape}", path=name) == alone, shape
            assert await compared.links("an empty page", path=note("Blank")) is not None
            await compared.links("a page without a header", path=note("No header"))
            await compared.links("a page with letters beyond ASCII", path=note("Caf\u00e9 quay"))
            await compared.links("a path wins over a draft", path=note("Kelp harbor"), **draft)

            untyped = await compared.links("a draft that finds a page without a type", draft_title="Untyped kelp")
            assert None in {item["type"] for item in untyped}
            both = await compared.links("a draft with both", **draft, draft_body="Kelp by the harbor wall.\n")
            assert both
            titled = await compared.links("a draft with a title only", **draft)
            await compared.links("a draft with a body only", draft_body="The stone wall\u2003of\x1cthe harbor.")
            assert len(await compared.links("a limit of one", **draft, limit=1)) == 1
            assert len(await compared.links("a limit of eight", **draft, limit=8)) == 8
            await compared.links("a limit past the search's own", **draft, limit=90)
            best = titled[0]["path"]
            for shape, link in {"by its path": best[:-3], "with an alias": f"{best}#part|shown",
                                "in capitals": best.removeprefix(at("")).upper()}.items():
                left = await compared.links(f"a draft that links the best hit {shape}", **draft, draft_body=f"[[{link}]]")
                assert best not in paths(left), shape
            short = best.removeprefix(at(""))[:-3]
            kept = await compared.links("a draft with a link in code", **draft, draft_body=f"`[[{short}]]`\n\n~~~\n[[{short}]]\n")
            assert best in paths(kept)
            named = await compared.links("a draft that links a title", **draft, draft_body=f"[[{titled[0]['title']}]]")
            assert best in paths(named), "a draft's link is not looked up"
            assert await compared.links("a draft of blanks", draft_title=" ", draft_body="\u2003\n") == []

            hub = next(item for item in titled if item["path"] == note("Tide hub"))
            assert hub["why"].endswith(" shared link(s) (hub)"), hub
            twins = await compared.links("two pages of one text", draft_title="Anchor")
            assert {note("one/Anchor"), note("two/Anchor")} <= set(paths(twins))
            # The search leaves a seed outside the managed folder to Python, because the graph holds no such page.
            wide = await compared.links("the whole vault", **draft, scope="vault", limit=30,
                                        reason="page_unported" if at("") else None)
            assert await compared.links("the whole vault without such a page", draft_title="Tide log 1", scope="vault")
            if at(""):
                found = await asyncio.to_thread(find.find, vault_root, query="Kelp abroad", scope="vault")
                assert "Reference/Kelp abroad.md" in [hit.path for hit in found], "control: the search finds it"
            assert "Reference/Kelp abroad.md" not in paths(wide)
            long = " ".join(f"kelp{word}" for word in range(500))
            await compared.links("a body past the first words", draft_body=f"harbor {long} anchor")

            served = len(compared.served)
            assert served >= 24, compared.served.keys()

            # What Python answers for now, each with the engine's reason.
            for shape, args, reason in (
                ("a page by its title", {"path": "Untyped kelp"}, "name_unresolved"),
                ("no page", {"path": note("Nowhere")}, "name_unresolved"),
                ("a page outside the managed folder", {"path": "Reference/Kelp abroad.md"}, "name_unresolved"),
                ("neither", {}, "args_unported"),
                ("a limit of none", {**draft, "limit": 0}, "args_unported"),
                ("a scope without the rest of the vault", {**draft, "scope": "kb-only"}, "args_unported"),
                ("another argument", {**draft, "target": "x"}, "args_unported"),
                ("another operation", {**draft, "operation": "context"}, "args_unported"),
                ("code inside a link", {**draft, "draft_body": "[[a `b` c]]"}, "args_unported"),
            ):
                reply = await asyncio.to_thread(engine_suggest, compared.engine_client, vault_root, {"operation": LINKS, **args})
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape
            for changed in ({"auto_rerank": True}, {"prefer_used": True}, {"config": {}}):
                def moved(state, changed=changed):
                    related = state["suggest"]["related"]
                    related = {**related, "defaults": {**related["defaults"], **changed}}
                    return {**state, "suggest": {**state["suggest"], "related": related}}

                reply = await asyncio.to_thread(
                    engine_suggest, compared.engine_client, vault_root, {"operation": LINKS, **draft}, state=moved)
                assert reply.reason == "registry_skew", changed

    asyncio.run(scenario())


def test_two_pages_of_nearly_one_score_stay_with_python(vault_root, engine, monkeypatch):  # noqa: F811
    """The score of a page adds its place in the search and the logarithm of its links, which two libraries can round to
    two numbers. The shipped weight brings no two pages so near, so this test takes the weight that does."""
    draft, related = {"draft_title": "Bollard"}, read_engine_suggest_state._related

    async def scenario():
        async with serving() as client:
            await filled(client, vault_root, {
                f"{NOTES}/Iron post.md": page(
                    "Iron post", "# Iron post\n\nA bollard. Each bollard holds a rope.\n", 1, updated="2025-03-01"),
                f"{NOTES}/Quay edge.md": page(
                    "Quay edge", f"# Quay edge\n\nThe stones end at a bollard.{' Below them lie the boats.' * 20}\n", 2),
                **{f"{NOTES}/Deck {at}.md": page(f"Deck {at}", f"# Deck {at}\n\nPlanks to the bollard. [[Quay edge]]\n", 10 + at)
                   for at in range(3)},
            })
            compared = Compared(asker(engine), vault_root)
            found = await asyncio.to_thread(find.find, vault_root, query="Bollard")
            links = {hit.path: hit.graph_in_degree for hit in found}
            [first, *others], hub = links, max(links, key=links.get)
            assert (first, links[first], hub) == (note("Iron post"), 0, note("Quay edge")), links
            alike = (1 - 1 / (others.index(hub) + 2)) / math.log1p(links[hub])
            orders = []
            for shape, weight, reason in (("alike", alike, "page_unported"), ("links less", alike * 0.99, None),
                                          ("links more", alike * 1.01, None)):
                monkeypatch.setattr(corpus_aware, "HUB_WEIGHT", weight)
                related.cache_clear()
                orders.append(paths(await compared.links(shape, reason=reason, **draft)))
            assert [order[0] for order in orders[1:]] == [first, hub]

    try:
        asyncio.run(scenario())
    finally:
        related.cache_clear()


def test_the_engine_prepares_a_note_exactly_as_python_does(vault_root, engine):  # noqa: F811
    async def scenario():
        async with serving() as client:
            pages = written()
            many = source_coverage.SCAFFOLD_EXCERPT_CHARS // source_coverage.MIN_EXCERPT_CHARS + 3
            for number in range(many):
                text = f"Watch {number}: " + "\u00e9\U0001f41a tide " * (number % 90)
                pages[f"{SOURCES}/Watch {number}.md"] = source(f"Watch {number}", text, 500 + number)
            await filled(client, vault_root, pages)
            compared = Compared(asker(engine), vault_root)

            one = await compared.note("one source", capture("Kelp talk"))
            assert one["suggested_note_type"] != "insight" and one["suggested_connections"]
            assert one["source_excerpts"][0]["collection_folder"] == "old/desk"
            for shape, name in {"its name": "Kelp talk", "a link": f"[[{capture('Kelp talk')[:-3]}|shown]]",
                                "a path below the folder": f"{SOURCES}/Kelp talk"}.items():
                assert await compared.note(f"one source by {shape}", name) == one, shape
            await compared.note("two sources", capture("Wall article"), capture("Kelp talk"))
            names = [name.removeprefix(f"{SOURCES}/")[:-3] for name in pages if name.startswith(SOURCES) and "Watch" not in name]
            seven = await compared.note("seven sources", *map(capture, names[:7]))
            assert seven["semantic_compilation"]["truncated"] and seven["suggested_title"].endswith(" + more")
            twice = await compared.note("one source twice", capture("Kelp talk"), capture("Wall article"), capture("Kelp talk"))
            assert len(twice["source_excerpts"]) == 3 and len(twice["semantic_compilation"]["full_source_reads"]) == 2
            gone = await compared.note("one source missing", capture("Kelp talk"), "No such talk", capture("Nowhere"), "Notes/Nowhere")
            assert len(gone["warnings"]) == 3
            fenced = await compared.note("a fenced capture", capture("Fenced talk"))
            assert "```" not in fenced["source_excerpts"][0]["excerpt"]
            edge = await compared.note("letters beyond ASCII at the edge of an excerpt", capture("Long talk"))
            assert edge["source_excerpts"][0]["excerpt"].endswith("\U0001f41a\u2026")
            # The kinds that are no text do not count: one of one is a session, and one of three is not.
            for shape, kinds, note_type in (
                ("no kind", ("Quiet talk", "Counted talk"), "insight"),
                ("one kind among pages without one", ("Quiet talk", "Counted talk", "Kelp talk", "Wall article"), None),
                ("one session of three", ("Kelp talk", "Wall article", "Late talk"), "insight"),
            ):
                reply = await compared.note(f"mixed kinds: {shape}", *map(capture, kinds))
                assert (reply["suggested_note_type"] == note_type) is (note_type is not None), shape
            await compared.note("a title of the caller", capture("Kelp talk"), suggested_title="Kelp `and` more {0} \u00e9")
            await compared.note("an empty title of the caller", capture("Kelp talk"), suggested_title="")
            marked = await compared.note("a title with its mark", capture("Marked talk"))
            assert marked["suggested_title"] == "Marked talk"
            await compared.note("sources without a word", capture("Quiet talk"), capture("Late talk"))
            await compared.note("a source without a heading", capture("Bare talk"))
            await compared.note("a note as a source", note("Tide hub"), note("No header"))
            watches = [capture(f"Watch {number}") for number in range(many)]
            full = await compared.note("more sources than the excerpts pay for", *watches)
            assert "excerpt omitted for 3 source(s)" in full["warnings"][0]
            assert [("excerpt" in item) for item in full["source_excerpts"]] == [True] * (many - 3) + [False] * 3
            assert len(compared.served) >= 20, compared.served.keys()

            for shape, args, reason in (
                ("no sources", {"sources": []}, "args_unported"),
                ("none found", {"sources": ["No such talk"]}, "args_unported"),
                ("a source by its id", {"sources": ["evermatter://memory/00000000-0000-4000-8000-000000000100"]}, "name_unresolved"),
                ("a heading of a source", {"sources": [f"{capture('Kelp talk')}#Capture"]}, "name_unresolved"),
                ("another argument", {"sources": [capture("Kelp talk")], "path": "x"}, "args_unported"),
            ):
                reply = await asyncio.to_thread(engine_suggest, compared.engine_client, vault_root, args)
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape

    asyncio.run(scenario())


def test_a_replaced_source_is_read_from_the_page_that_speaks_for_it(vault_root, engine):  # noqa: F811
    """A person takes words back. The note must stand on the page that replaced them, through each correction."""
    async def scenario():
        async with serving() as client:
            async def tool(name: str, args: dict) -> dict:
                reply = (await client.call_tool(name, args, raise_on_error=False)).structured_content
                assert "error" not in reply, reply
                return reply

            await filled(client, vault_root, written())
            compared = Compared(asker(engine), vault_root)
            told, chain = "The lantern shelf is twelve steps long.", []
            for title, text in (("Shelf as first told", told), ("Lantern shelf", "The lantern shelf is ten steps long."),
                                ("Lantern shelf again", "The lantern shelf is nine steps long.")):
                args = {"title": title, "source_kind": "session", "content": text}
                if chain:
                    old = await tool("read_page", {"page": chain[-1]})
                    args["options"] = {"correction": {
                        "supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "It was shorter."}}
                chain.append((await tool("save_source", args))["path"])
                await settled(vault_root, chain)
                reply = await compared.note(f"{len(chain)} pages", chain[0], capture("Kelp talk"))
                assert reply["suggested_sources"][0] == chain[-1].removesuffix(".md")
                assert (told in json.dumps(reply)) is (len(chain) == 1)
            draft = await compared.links("a draft on the shelf", draft_title="Lantern shelf")
            assert chain[-1] in paths(draft) and not set(chain[:-1]) & set(paths(draft))
            assert len(compared.served) == 4
            seed = {"operation": LINKS, "path": chain[0]}
            assert (await asyncio.to_thread(engine_suggest, compared.engine_client, vault_root, seed)).reason == "replaced"

            # Python skips a source whose receipt it cannot read, with a warning. The engine leaves that to it.
            receipts = sorted(source_corrections.receipt_root(vault_root).glob("*.json"))
            assert len(receipts) == 2
            for receipt in receipts:
                receipt.write_text("{}", encoding="utf-8")
            await compared.note("a damaged receipt", chain[0], capture("Kelp talk"), reason="replaced")

    asyncio.run(scenario())


def test_another_caller_and_a_policy_are_left_to_python(vault_root, engine):  # noqa: F811
    async def scenario():
        async with serving() as client:
            await filled(client, vault_root, written())
            compared = Compared(asker(engine), vault_root)
            asked = ({"operation": LINKS, "draft_title": "Kelp harbor"}, {"sources": [capture("Kelp talk")]})

            async def reasons(**frame) -> set[str | None]:
                replies = [await asyncio.to_thread(engine_suggest, compared.engine_client, vault_root, args, **frame)
                           for args in asked]
                assert all(reply.reply is None or reply.served for reply in replies)
                return {reply.reason for reply in replies}

            assert await reasons() == {None}
            assert await reasons(principal=lambda who: {**who, "is_owner": False}) == {"not_owner"}
            assert await reasons(principal=lambda who: {
                **who, "ceiling": {**who["ceiling"], "denied_scope_ids": ["s"]}}) == {"connector_boundary"}
            tombstones = policy.governance_root(vault_root) / lifecycle.TOMBSTONE_DIR
            tombstones.mkdir(parents=True)
            assert await reasons() == {"governance"}
            tombstones.rmdir()
            # A folder that takes no writes is no place for a link: Python leaves its pages out.
            rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
            for text, reason in (("excluded: [Archive]", "governance"), ("readonly: [Notes]", "governance"), ("readonly: []", None)):
                rules.write_text(f"{text}\n", encoding="utf-8")
                assert await reasons() == {reason}, text
            rules.unlink()
            assert await reasons() == {None}

    asyncio.run(scenario())


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_the_engine_suggests_by_meaning_as_python_does(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    install_encoder(tmp_path / "model", monkeypatch)

    async def scenario():
        async with serving() as client:
            pages = {path: text for path, text in written().items() if path.count("/") == NOTES.count("/") + 1}
            await filled(client, vault_root, pages)
            await embedded(vault_root)
            compared = Compared(asker(engine), vault_root)
            early = await asyncio.to_thread(
                engine_suggest, compared.engine_client, vault_root, {"operation": LINKS, "draft_title": "Kelp"})
            assert early.reason in (None, "warming")
            await warmed(client, compared.engine_client, vault_root)
            shapes = {
                "a title": {"draft_title": "Kelp harbor tide"}, "a body": {"draft_body": "The stone wall and the anchor."},
                "both": {"draft_title": "Rope", "draft_body": "winter lantern pilot census"},
                "one": {"draft_title": "Harbor wall survey", "limit": 1}, "a page": {"path": note("Harbor tide")},
                "a hub": {"path": note("Tide hub")}, "a page of no words": {"path": note("Blank")},
            }
            for shape, args in shapes.items():
                await compared.links(shape, **args)
            # A search says when nothing shows yet that the vectors cover the vault. These two say nothing of it.
            with monkeypatch.context() as patch:
                patch.setattr(recall_migration, "coverage_unchecked", lambda _root: True)
                await compared.links("vectors that may miss a page", **shapes["both"])
            await compared.note("one source", capture("Kelp talk"))
            await compared.note("three sources", *map(capture, ("Wall article", "Fenced talk", "Kelp talk")))
            why = " ".join(item["why"] for reply in compared.served.values() if isinstance(reply, list) for item in reply)
            assert "semantic #" in why and "keyword #" in why and "(hub)" in why

            # Copies of one text score alike, and the worker leaves them in no order. The text names their places, so
            # the engine cannot tell which one Python writes.
            twins = [kbdir.managed_join(path) for path in written() if "Anchor" in path]
            for path in twins:
                await asyncio.to_thread(save, vault_root, path, page("Anchor", "# Anchor\n\nAn anchor in the mud.\n"))
            await settled(vault_root, twins)
            await embedded(vault_root)
            await warmed(client, compared.engine_client, vault_root)
            await compared.links("two pages of one vector", draft_title="Anchor", reason="vector_lane")

    readiness.reset()
    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()


def test_a_search_that_the_engine_refuses_and_an_empty_one(vault_root, engine, monkeypatch):  # noqa: F811
    """Python answers a search that fails with an empty list. The engine never passes a refusal off as one."""
    async def scenario():
        async with serving() as client:
            await filled(client, vault_root, written())
            compared = Compared(asker(engine), vault_root)
            assert await compared.links("no page has the word", draft_title="zzz") is not None
            args = {"operation": LINKS, "draft_title": "Kelp \u0301"}
            reply = await asyncio.to_thread(engine_suggest, compared.engine_client, vault_root, args)
            assert (reply.status, reply.reason) == ("not_served", "args_unported"), "a mark that both may read apart"
            harbor = {"path": note("Harbor tide")}
            assert await compared.links("a page with links", **harbor)
            fail_derivation(compared, note("Harbor tide"))
            await compared.links("a page whose rows are behind", reason="derivation_behind", **harbor)
            with monkeypatch.context() as patch:
                def failing(*_args, **_kwargs):
                    raise RuntimeError("no search")

                patch.setattr(find, "find", failing)
                assert corpus_aware.suggest_related(vault_root, title="Kelp", body="") == []

    asyncio.run(scenario())


def test_the_state_says_what_the_worker_uses(vault_root):
    """A default that `find.find` changes, or a new one, must reach the engine."""
    state = read_engine_suggest_state.suggest_frame_state(vault_root)
    json.dumps(state)
    defaults = state["related"]["defaults"]
    assert defaults["auto_rerank"] is False and defaults["rerank"] is None
    assert not {"query", "limit", "mode", "graph", "scope", "prefer_compiled", "vault_root"} & set(defaults)
    compilation = state["compilation"]
    assert compilation["leaning"] and compilation["note_type"] not in compilation["leaning"].values()
    assert set(compilation["outlines"]) == {compilation["note_type"], *compilation["leaning"].values()}
    assert all(len(outline) == 2 for outline in compilation["outlines"].values())
    assert public_call("search_memory", {"query": "kelp"})
