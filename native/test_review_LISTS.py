"""What a blind review of the lists, the registries, the map and the connections of the read engine found.

Python is the oracle, as in the parity tests whose vaults this file uses. The first part holds the defects: each docstring
there says what a person saw before the repair. The second part holds conditions that no other test noticed when they were
taken out.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_LISTS.py`` runs it.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from test_connect_parity import (
    PATIENT,
    built_engine,  # noqa: F401
    change,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    init,
    page,
    read_engine_client,
    release,  # noqa: F401
    run,
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_graph_context_parity import Around
from test_lists_parity import shelf  # noqa: F401
from test_map_parity import on, settled
from test_map_parity import page as noted
from test_map_parity import side as chart  # noqa: F401
from test_query_records_parity import LINKS, collection, published
from test_read_page_parity import call
from test_registry_reads_parity import Side as Registries
from test_relation_suggest_parity import REGISTRY, SUGGEST, Suggesting, old, unit
from test_search_parity import serving

from evermatter import commands, find, read_door_names
from evermatter.governance import raw_protection

pytestmark = pytest.mark.timeout(400)


class Connections(Suggesting, Around):
    """A vault whose frames carry what each read of the connections needs."""

    async def looked_up(self) -> None:
        """Let Python's index of links see the files as they are now. In a service its file watcher does this."""
        find.evict_resolver_caches(self.root)
        assert await asyncio.to_thread(find.await_query_resolver_build, self.root, 60) is not None

    def by_hand(self, path: str, text: str) -> str:
        """A file that a person puts into the vault with another program."""
        file = Path(self.root, path)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return path

    async def left_alone(self, reason: str, **args) -> dict:
        """Python's reply to a call that the engine leaves to it."""
        await self.refused(reason, **args)
        self.served += 1
        return await self.oracle(args)

    async def recorded(self, **args) -> set[str]:
        return {record["path"] for record in (await self.ask(args)).records}


def opened(kind, request, tmp_path, monkeypatch, coordinator, socket):
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    client = read_engine_client.ReadEngineClient(socket, **PATIENT)
    client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator) as root:
        yield kind(root, client, request.param == "nested")


@pytest.fixture(params=["nested", "root"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    yield from opened(Connections, request, tmp_path, monkeypatch, coordinator_url, engine[1])


@pytest.fixture(params=["nested", "root"])
def registries(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    yield from opened(Registries, request, tmp_path, monkeypatch, coordinator_url, engine[1])


# --- Defects ---------------------------------------------------------------------------------


def test_a_link_to_a_file_that_the_store_does_not_own_is_left_to_python(side):
    """A person keeps a plan as a file of their own in the folder ``Planning`` and asks for the relations of a draft that
    links it. Python suggests the plan. With the engine on, the answer said that there is nothing to suggest."""
    plan = f"{side.base}Planning/Season plan.md"

    async def scenario():
        await side.fill({f"{side.notes}/Rope walk.md": page(1, "Rope walk")})
        side.by_hand(plan, page(2, "What the summer holds"))
        await side.looked_up()
        # By its path, its name, its title, and its name in other letters.
        for link in ("Planning/Season plan", "Season plan", "What the summer holds", "SEASON PLAN"):
            told = await side.left_alone("page_unported", operation=SUGGEST, draft_title="Hemp", draft_body=f"As in [[{link}]].")
            assert [candidate["to"] for candidate in told["candidates"]] == [plan], link
        await side.same(operation=SUGGEST, draft_title="Hemp", draft_body="As in [[Rope walk]] and [[Tide plan]].")
        # The name of a file goes before the title of a note.
        await side.fill({f"{side.notes}/Harvest.md": page(3, "Season plan")})
        told = await side.left_alone("page_unported", operation=SUGGEST, draft_title="Hemp", draft_body="As in [[Season plan]].")
        assert [candidate["to"] for candidate in told["candidates"]] == [plan]

    run(side, scenario)


def test_a_name_that_a_file_outside_of_the_store_shares_is_left_to_python(side):
    """A note and a person's own file in ``Planning`` have one name. Python takes a link by that name for ambiguous and
    suggests nothing. With the engine on, the answer named the note, as if the link could only mean that one."""
    async def scenario():
        await side.fill({f"{side.notes}/Season plan.md": page(1, "The plan of the season"),
                         f"{side.notes}/Ledger.md": old(3, "Ledger", "See [[Season plan]].")})
        calls = [(reason, {"operation": operation, **args}, field) for reason, operation, args, field in (
            ("page_unported", SUGGEST, {"draft_title": "Hemp", "draft_body": "As in [[Season plan]]."}, "candidates"),
            ("name_unresolved", "context", {"path": f"{side.notes}/Ledger.md"}, "neighborhood"),
            ("name_unresolved", "graph-context", {"path": f"{side.notes}/Ledger.md"}, "neighborhood"))]
        for _, args, field in calls:
            assert (await side.same(**args))[field]
        side.by_hand(f"{side.base}Planning/Season plan.md", page(2, "Another plan"))
        await side.looked_up()
        for reason, args, field in calls:
            assert (await side.left_alone(reason, **args))[field] == []

    run(side, scenario)


@pytest.mark.parametrize("operation", ["context", "graph-context"])
def test_a_path_with_a_dot_in_its_name_needs_its_ending(side, operation):
    """A person asks for the note ``Release 1.2`` by its path without ``.md``. Python takes what follows the dot for the
    ending and says that the file does not exist. With the engine on, the same call gave the whole note."""
    async def scenario():
        await side.fill({f"{side.notes}/Release 1.2.md": page(1, "What release two holds")})
        asked = {"operation": operation, "path": f"{side.notes}/Release 1.2"}
        await side.same(operation=operation, path=f"{side.notes}/Release 1.2.md")
        with pytest.raises(Exception, match="does not exist"):
            await side.oracle(asked)
        await side.refused("name_unresolved", **asked)

    run(side, scenario)


@pytest.mark.parametrize(("name", "title"), [("List.md", "The list"), ("Tide ", "Tide")], ids=["two endings", "a space at its end"])
def test_a_neighbour_with_an_odd_name_is_pythons(side, name, title):
    """A note links the file ``List.md.md``, or one whose name ends in a space. Python rebuilds the path from the name and
    then finds no such page, so the pack shows no neighbour. With the engine on, the pack showed one more."""
    async def scenario():
        await side.fill({f"{side.notes}/{name}.md": page(1, title),
                         f"{side.notes}/Ledger.md": page(2, "Ledger", f"See [[{title}]].")})
        await side.looked_up()
        assert (await side.same(operation="context", path=f"{side.notes}/Ledger.md"))["neighborhood"] == []

    run(side, scenario)


def test_a_finding_of_a_registry_names_no_page(registries):
    """The overlay of a vocabulary cannot be read. The reply says so at the place ``entries``. The door took that word for
    the path of a page without a record, so it never served this registry while a person had to repair it."""
    async def scenario():
        await registries.fill({f"{registries.base}_Schema/document-forms.yaml": "schema_version: 1\nentries: [\n"})
        # `same` asks the door too.
        told = await registries.same("inspect", "document-forms")
        assert "entries" in {finding["path"] for finding in told["findings"]}

    run(registries, scenario)


def test_the_door_asks_for_the_record_of_a_page_whose_type_is_directory():
    """A listing marks a folder with the ``type`` ``directory``, and a folder has no record. In a pack ``type`` is what the
    page's own header says. The door skipped a page with that type, so it left without anybody deciding."""
    shown = {"path": "Notes/Insights/Harbour.md", "title": "Harbour", "type": "directory"}
    for operation in ("context", "graph-context"):
        for part in ("documents", "neighborhood"):
            assert read_door_names.unrecorded("connect_memory", {"operation": operation}, {part: [shown]}, [])
    listed = {"path": "Notes/Insights/Harbour", "name": "Harbour", "type": "directory"}
    assert not read_door_names.unrecorded("browse_memory", {}, {"entries": [listed]}, [])


@pytest.mark.parametrize("operation", ["context", "graph-context"])
def test_a_pack_repeats_an_empty_argument_as_it_was_given(side, operation):
    """An agent asks for the notes with one kind of observation and sends the path as an empty text. Python's pack repeats
    the empty text in ``seed``. With the engine on, the pack said ``null`` there."""
    async def scenario():
        await side.fill({f"{side.notes}/Tar.md": page(1, "Tar", "## Observations\n- [risk] It burns")})
        plain = {"operation": operation, "categories": ["risk"]}
        assert (await side.same(**plain))["seed"]["path"] is None
        assert (await side.same(**plain, path=""))["seed"]["path"] == ""
        for name in ("query", "unit_ref", "entity_family", "traversal_profile"):
            args = {**plain, name: ""}
            served, oracle = await side.ask(args), await side.oracle(args)
            assert served.status == "not_served" or served.reply == oracle, name

    run(side, scenario)


# --- Conditions that no other test noticed when they were taken out --------------------------


def test_the_trash_of_a_protected_file_is_left_to_python(shelf):  # noqa: F811
    """Without these checks the list of the trash names a file or a folder that the owner put under raw protection."""
    day, name = "2026-11-01", f"{raw_protection.PREFIX}tides"
    shelf.entry(day, "plain.bin")
    shelf.same({"operation": "trash-list"})
    shelf.folder(f"{shelf.trash}/{day}/{name}")
    shelf.refused({"operation": "trash-list"}, "governance")
    (shelf.root / shelf.trash / day / name).rmdir()
    shelf.entry(day, "other.bin", original_path=f"{shelf.base}Tools/{name}/depths.bin")
    shelf.refused({"operation": "trash-list"}, "governance")


def test_a_held_item_with_a_control_character_is_left_to_python(shelf):  # noqa: F811
    """Without this check a control character in the time of a held file is written with another escape than Python's."""
    shelf.held_page("Tools/a.md")
    shelf.same({"mode": "held"})
    shelf.held_page("Tools/b.md", at="2026-11-10T09:00:00Z\b")
    shelf.refused({"mode": "held"}, "page_unported")


def test_a_long_note_in_the_trash_is_left_to_python(shelf):  # noqa: F811
    """Without this check the engine shows an entry of the trash whose note is longer than Python reads."""
    meta = {"original_path": f"{shelf.base}Tools/plain.bin", "trashed_at": "2026-11-01T10:00:00Z"}
    shelf.entry("2026-11-01", "plain.bin", meta)
    shelf.same({"operation": "trash-list"})
    shelf.note("2026-11-01", "plain.bin", {**meta, "reason": "x" * 2**20})
    shelf.refused({"operation": "trash-list"}, "page_unported")


def test_the_place_that_a_trashed_file_had_has_a_record(shelf):  # noqa: F811
    """Without this record the door cannot decide again about the page that a line of the trash names."""
    shelf.entry("2026-11-01", "plain.bin")
    shelf.same({"operation": "trash-list"})
    told = [record["path"] for record in shelf.engine({"operation": "trash-list"}).records]
    assert f"{shelf.base}Tools/plain.bin" in told


def test_a_registry_that_the_caller_may_not_read_is_left_to_python(registries):
    """Without this check the engine reads the words of a vocabulary to a caller for whom the worker found it closed."""
    async def scenario():
        await registries.same("inspect", "statuses")

        def closed(held: dict) -> dict:
            held = registries.state_of("statuses")(held)
            registry = held["registry_reads"]["registry"]
            assert registry["admitted"] is True
            return {**held, "registry_reads": {**held["registry_reads"], "registry": {**registry, "admitted": False}}}

        for operation in ("inspect", "history"):
            await registries.refused("governance", operation, "statuses", frame={"state": closed})

    run(registries, scenario)


def test_counts_from_a_catalogue_of_another_shape_are_left_to_python(registries):
    """Without this check the numbers beside the words of a vocabulary come from rows that an older release made."""
    async def scenario():
        await registries.fill({f"{registries.notes}/Zulu.md": page(1, "Zulu")})
        await registries.same("inspect", "domains")
        change(registries, "UPDATE meta SET value = '0' WHERE key = 'schema_version'")
        assert (await registries.ask({"operation": "inspect", "subject": "domains"})).status == "not_served"

    run(registries, scenario)


def test_a_page_that_proposes_nothing_has_a_record(side):
    """That a page proposes nothing tells of the page. Without this record the door does not decide again about it."""
    async def scenario():
        await side.fill({f"{side.notes}/Ledger.md": page(1, "Ledger")})
        asked = {"operation": "suggest-relations", "path": f"{side.notes}/Ledger.md"}
        assert await side.suggested(path=asked["path"]) == []
        assert [record["path"] for record in (await side.ask(asked)).records] == [asked["path"]]

    run(side, scenario)


def test_a_page_that_the_limit_leaves_out_has_a_record(side):
    """That a list stops at its limit tells of the pages behind it. Without their records the owner could close one of them
    during the call, and the reply would still leave."""
    rope, tar, one, two = (f"{side.notes}/{name}.md" for name in ("Rope walk", "Tar kettle", "One", "Two"))
    benches = {f"{side.notes}/Bench {at}.md": page(5 + at, f"Bench {at}") for at in range(3)}
    # A name without brackets is no link of the body, and Python proposes three targets of a page's units at most. So the
    # question that both pages answer is known by the page that shares it, and by nothing else.
    answers = [f"answers: {name}" for name in ("Bench 0", "Bench 1", "Bench 2", "Tar kettle")]
    pages = {f"{side.base}_Schema/relation-registry.yaml": REGISTRY, rope: page(1, "Rope walk"), tar: page(2, "Tar kettle"),
             **benches, one: old(3, "One", unit("Claim", "It is mended.", "c-1", *answers)),
             two: old(4, "Two", unit("Claim", "It holds.", "c-1", answers[-1]))}

    async def scenario():
        await side.fill(pages)
        draft = {"operation": SUGGEST, "draft_title": "Hemp", "draft_body": "[[Rope walk]] [[Tar kettle]]", "limit": 1}
        assert [candidate["to"] for candidate in (await side.same(**draft))["candidates"]] == [rope]
        assert await side.recorded(**draft) == {rope, tar}
        asked = {"operation": SUGGEST, "path": one}
        assert {candidate["to"] for candidate in (await side.same(**asked))["candidates"]} == {two, *benches}
        assert (await side.same(**asked, limit=0))["candidates"] == []
        assert await side.recorded(**asked, limit=0) == {one, two, tar, *benches}

    run(side, scenario)


def test_a_link_to_the_former_file_of_a_row_is_left_to_python(side):
    """A collection moved from files into the store. Python still suggests the row by the path of the file that it had.
    Without this check the engine says that there is nothing to suggest."""
    register, former = (f"{side.base}Records/Pilots/{name}.md" for name in ("_collection", "Items/Wren"))
    draft = {"operation": SUGGEST, "draft_title": "Hemp", "draft_body": "As [[Records/Pilots/Items/Wren]] says."}

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {"title": "First slip", "type": "insight", "unlinked_reason": "standalone",
                                               "content": "A slip.\n\n## Observations\n- [finding] A first slip"})
            await collection(client, register, LINKS, [{"pilot": "Wren"}])
            await published(side.root)
            await side.settled()
            assert (await side.same(**draft))["candidates"] == []
            change(side, "UPDATE item_rows SET view_path = ?", former)
            told = await side.left_alone("page_unported", **draft)
            assert [candidate["to"] for candidate in told["candidates"]] == [former]

    asyncio.run(scenario())


def test_a_relationship_of_another_page_is_no_edge_of_the_map(chart):  # noqa: F811
    """The store binds a relationship to the reference of its page. Without this check the map draws the line of a
    relationship that was made for another page, which Python leaves out."""
    async def scenario(client):
        await chart.begin(client)
        await chart.fill({"Router.md": noted("Router", "## Observations\n- [finding] The router hums\n",
                                             exomem_id="11111111-1111-4111-8111-111111111111"),
                          "Collet.md": noted("Collet", exomem_id="22222222-2222-4222-8222-222222222222")})
        router = f"{chart.folder}/Router.md"
        await chart.on_store(lambda: commands.op_observe_memory(
            chart.root, path=router, operation="add", category="finding", content="A new collet runs true.",
            relations=[{"kind": "supports", "target": f"[[{chart.folder}/Collet]]"}]))
        await settled(chart.root, [router])
        assert "supports" in {edge["relation_type"] for edge in (await chart.same("a relationship"))["edges"]}
        await chart.execute("UPDATE graph_edges SET metadata = json_set(metadata, '$.bound_source_parent', ?) "
                            "WHERE json_extract(metadata, '$.bound_source_parent') IS NOT NULL",
                            "evermatter://memory/33333333-3333-4333-8333-333333333333")
        assert "supports" not in {edge["relation_type"] for edge in (await chart.same("one of another page"))["edges"]}

    on(chart, scenario)
