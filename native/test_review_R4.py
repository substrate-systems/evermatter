"""An outside review of the engine's search: what it found, and what no other test notices.

Python is the oracle, as in ``test_search_hunt``, whose vault and comparison this file uses. The first part holds one
test for each defect that it found. The second part holds the tests for changes to the engine that every other test let pass. The
last part is a generator over what the hunt's one leaves out: datasets, collections whose rows cite pages, Sources that
another page replaced, and notes that a newer note replaced.
"""

from __future__ import annotations

import asyncio
import functools
import io
import json
import operator
import random
import re
import sqlite3
import struct
import sys
import time
import zlib
from contextlib import closing
from datetime import timedelta
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    INSIGHTS,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    vault_root,  # noqa: F401
)
from test_search_hunt import (  # noqa: E402
    WARMING,
    Side,
    Tally,
    difference,
    file_dataset,
    side,  # noqa: F401
    titles,
)
from test_search_parity import (  # noqa: E402
    CARGO,
    PAGES,
    SIGHTINGS,
    engine_search,
    extracted,
    file_page,
    filed,
    linked,
    public_call,
    python_search,
    same_deep_search,
    serving,
    settled,
)
from test_vector_search_parity import embedded, install_encoder, warmed  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    dataset_values,
    find,
    index_paths,
    preserve,
    read_engine_client,
    read_engine_search_state,
    readiness,
    server_transfer,
    sidecar_store,
    source_corrections,
)
from evermatter.collection_store import connection  # noqa: E402
from evermatter.vault_store import derivation, derive, vectors  # noqa: E402
from evermatter.vault_store import read as store_read  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_search_hunt`: held by the module, the shared fixtures isolate its tests also without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

BOTH = pytest.mark.parametrize("side", ["nested", "root"], indirect=True)


def under(side: Side, path: str) -> str:  # noqa: F811
    """`path` below the folder that the vault's layout gives to the pages."""
    return f"Knowledge Base/{path}" if side.folder.startswith("Knowledge Base/") else path


# --- Sources that another page replaced ------------------------------------------------------


def picture(shade: int) -> bytes:
    """A small grey picture."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = (b"\0" + bytes([shade]) * 8) * 8
    header = struct.pack(">IIBBBBB", 8, 8, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


async def keep_picture(root: Path, name: str, shade: int, folder: str = "scans") -> str:
    """Keep a picture as the service files an upload, and return the page that describes it."""
    card = await asyncio.to_thread(
        server_transfer._preserve_under_guard, root, preserve.preserve_stream, scope="harbor", category=folder,
        filename=name, max_bytes=1 << 20, stream=io.BytesIO(picture(shade)))
    return card["sidecar_path"]


async def replace(client, path: str, title: str, content: str) -> str:
    """Replace the Source at `path` as a person's agent does, and return the new page."""
    old = await call(client, "read_page", {"page": path})
    new = await call(client, "save_source", {
        "title": title, "source_kind": "session", "content": content,
        "options": {"correction": {"supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "A slip."}}})
    return new["path"]


def shown_pictures(reply: dict) -> list[list[str]]:
    return [[shown["path"] for shown in hit["pictures"]] for hit in reply["hits"] if "pictures" in hit]


async def album(side: Side, client) -> tuple[list[str], dict]:  # noqa: F811
    """A note that links four pictures, of which the first was replaced, and a search that finds the note."""
    await side.begin(client)
    names = ("winch deck", "quay lamp", "pilot hut", "anvil shed")
    cards = [await keep_picture(side.root, f"{name}.png", 40 * at) for at, name in enumerate(names)]
    await settled(side.root, cards)
    links = " ".join(f"[[{card.removesuffix('.md')}]]" for card in cards)
    await side.write({f"{side.folder}/Lantern album.md": file_page(1, "Lantern album", f"Zinc folio. {links}", type="insight")})
    search = {"query": "zinc", "types": ["insight"]}
    served, oracle, logged = await side.ask(client, search)
    assert served.status == "served", served
    assert shown_pictures(served.reply) == [cards[:3]] and oracle["hits"][0]["pictures_truncated"], "control: three of the four"
    assert not difference(served, oracle, logged)
    new = await replace(client, cards[0], "Winch deck again", "The deck is empty.")
    await settled(side.root, [new])
    return cards, search


VECTORS = pytest.mark.parametrize("engine", [1 << 30], indirect=True)


def with_vectors(root: Path, engine, tmp_path: Path, monkeypatch, scenario) -> None:  # noqa: F811
    """Run `scenario(client, engine_client)` over three notes that both sides rank by their vectors."""
    install_encoder(tmp_path / "model", monkeypatch)
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def run() -> None:
        async with serving() as client:
            await client.call_tool(*public_call(*PAGES[0]))
            for at, (name, words) in enumerate({"Tide wall": "kelp harbor tide stone", "Anchor census": "anchor winter rope",
                                                "Harbor lantern": "lantern pilot"}.items(), 31):
                path = f"{INSIGHTS}/{name}.md"
                await asyncio.to_thread(save, root, path, file_page(at, name, f"{words}.", type="insight"))
                await settled(root, [path])
                await embedded(root)
            await warmed(client, engine_client, root)
            await scenario(client, engine_client)

    readiness.reset()
    try:
        asyncio.run(run())
    finally:
        readiness.reset()


# --- Defects ---------------------------------------------------------------------------------


@BOTH
def test_a_note_shows_no_picture_that_was_replaced(side):  # noqa: F811
    """A person replaces a picture that they kept by mistake. A search that finds a note with a link to it must not go on
    to show the old picture beside the note, whichever of the two sides answers."""
    async def run() -> None:
        async with serving() as client:
            cards, search = await album(side, client)
            served, oracle, logged = await side.ask(client, search)
            assert served.status == "served", served
            assert cards[0] not in json.dumps(oracle.get("hits", [])[0].get("pictures", [])), "no old picture"
            assert not difference(served, oracle, logged)

    asyncio.run(run())


def test_a_read_of_a_note_shows_no_picture_that_was_replaced(side):  # noqa: F811
    """The same as above when the person opens the note, which must not come with the picture that was replaced."""
    async def run() -> None:
        async with serving() as client:
            cards, _ = await album(side, client)
            page = await call(client, "read_page", {"page": f"{side.folder}/Lantern album.md"})
            assert [shown["path"] for shown in page["pictures"]] == cards[1:]

    asyncio.run(run())


@VECTORS
def test_a_search_says_so_when_its_only_note_still_waits_for_its_vectors(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """A person saves a note and searches for its meaning at once, within its tag. A moment later the same search finds the
    note. A reply of "not found" would be wrong, so it must say that a part of the search was not ready, as the lane of
    units does for the same gap."""
    async def scenario(client, _engine_client) -> None:
        drain, search = vectors.drain, {"query": "kelp", "tags": ["quay"]}
        monkeypatch.setattr(vectors, "drain", lambda *_args, **_options: vectors.Drained(blocked="held by this test"))
        path = f"{INSIGHTS}/Quay ladder.md"
        await asyncio.to_thread(save, vault_root, path, file_page(41, "Quay ladder", "harbor tide.", type="insight", tags=["quay"]))
        await settled(vault_root, [path])
        early = await python_search(client, search)
        monkeypatch.setattr(vectors, "drain", drain)
        await embedded(vault_root)
        later = await python_search(client, search)
        assert titles(later) == ["Quay ladder"] and "notice" not in later, f"control: with its vectors the note is found: {later}"
        assert titles(early) == [], "control: without them it is not"
        # The public reply says a gap in one sentence, in place of the engine's own keys for it.
        assert early.get("notice") == commands._SEARCH_NOTICE_WARMING, early  # noqa: SLF001

    with_vectors(vault_root, engine, tmp_path, monkeypatch, scenario)


@VECTORS
@BOTH
def test_a_page_that_could_not_be_indexed_stops_only_the_searches_that_show_it(side, monkeypatch):  # noqa: F811
    """The store keeps the bytes of a page that it cannot index and tries again later. Until then Python still searches all
    the others, and says that a saved page may be missing. An engine that waits for the page leaves every search to Python."""
    shed, loft, bad = f"{side.folder}/Net shed.md", f"{side.folder}/Sail shed.md", set()
    derive_paths = derive.derive_paths

    def failing(tx, root, **named):
        if bad & {*named["written"], *named["removed"]}:
            raise RuntimeError("no rows for this page")
        return derive_paths(tx, root, **named)

    monkeypatch.setattr(derive, "derive_paths", failing)
    # The store tries again after the test. A second attempt that began before `waits_again` would write its failure after it.
    later = derivation._stamp(derivation._now() + timedelta(hours=1))  # noqa: SLF001
    monkeypatch.setattr(derivation, "_retry_at", lambda _attempts: later)
    asked = ("spruce oars", "cork floats", "hemp rope", "sisal twine", "canvas bolts")
    other, itself, link, ending, first = ({"query": words, "types": ["insight"]} for words in asked)

    async def fails(path: str, text: str) -> None:
        def failed() -> bool:
            with closing(sqlite3.connect(f"file:{connection.store_path(side.root)}?mode=ro", uri=True)) as store:
                row = store.execute("SELECT failed_code FROM store_derivation_queue WHERE path = ?", (path,)).fetchone()
            return row is not None and row[0] is not None

        bad.add(path)
        await asyncio.to_thread(save, side.root, path, text)
        async with asyncio.timeout(60):
            while not await asyncio.to_thread(failed):
                await asyncio.sleep(0.05)

    def waits_again() -> None:
        """Leave the page as a batch that failed leaves it: it waits, and no reason is known."""
        with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store, store:
            store.execute("UPDATE store_derivation_queue SET attempts = 1, failed_code = NULL, retry_at = '9999-12-31T00:00:00Z'")

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await side.write({
                shed: file_page(51, "Net shed", "Cork floats dry in the shed.", type="insight"),
                f"{side.folder}/Oar rack.md": file_page(52, "Oar rack", "Spruce oars hang here.", type="insight"),
                f"{side.folder}/Rope list.md": file_page(53, "Rope list", "Hemp rope is in the [[Net shed]].", type="insight"),
                f"{side.folder}/Twine list.md": file_page(54, "Twine list", "Sisal twine is in the [[Net shed.MD]].", type="insight"),
            })

            async def all_served() -> None:
                for search, title in ((other, "Oar rack"), (itself, "Net shed"), (link, "Rope list"), (ending, "Twine list")):
                    served, oracle, logged = await side.ask(client, search)
                    assert titles(oracle)[0] == title and "notice" not in oracle, f"control: {oracle}"
                    assert served.status == "served", (search, served)
                    assert not difference(served, oracle, logged)

            await all_served()
            await fails(shed, file_page(51, "Net shed", "Cork floats went to the loft.", type="insight"))
            await settled(side.root, [])
            served, oracle, logged = await side.ask(client, other)
            assert titles(oracle)[0] == "Oar rack" and oracle["notice"] == store_read._DERIVED_BEHIND_NOTICE, "control"  # noqa: SLF001
            assert served.status == "served", served
            assert not difference(served, oracle, logged)
            deep = await same_deep_search(client, side.engine, side.root, side.log, other)
            assert deep["notice"] == oracle["notice"], "control"
            # Python shows the page, and the name of a page that a link means, from the bytes.
            for search in (itself, link, ending):
                served, oracle, _ = await side.ask(client, search)
                assert oracle["hits"], "control"
                assert (served.status, served.reason) == ("not_served", "derivation_behind"), (search, served)
            # A page that failed the first time has no row at all, so only its path leads the link to it, in this ending too.
            await fails(loft, file_page(55, "Winter loft", "The sails lie here.", type="insight"))
            await side.write({
                f"{side.folder}/Canvas list.md": file_page(56, "Canvas list", "Canvas bolts are in the [[Sail shed.MD]].", type="insight")})
            served, oracle, _ = await side.ask(client, first)
            assert titles(oracle)[0] == "Canvas list" and "Winter loft" in str(oracle["hits"][0]), f"control: {oracle}"
            assert (served.status, served.reason) == ("not_served", "derivation_behind"), served
            await asyncio.to_thread(waits_again)
            served = await asyncio.to_thread(engine_search, side.engine, side.root, other)
            assert (served.status, served.reason) == ("not_served", "derivation_behind"), "a page that waits stops every search"
            bad.clear()
            await side.write({
                shed: file_page(51, "Net shed", "Cork floats are back in the shed.", type="insight"),
                loft: file_page(55, "Winter loft", "The sails lie here again.", type="insight")})
            await all_served()

    asyncio.run(run())


@pytest.mark.parametrize("chained", [False, True])
def test_a_page_that_is_its_own_source_does_not_end_the_engine(vault_root, engine, tmp_path, monkeypatch, chained):  # noqa: F811
    """The page of a picture names its own file as the film that it was cut from, or a picture was cut from a picture that
    was cut from a film. A search by meaning that comes across it must not end the engine: a release build aborts as a
    whole, with every other request that it holds. The engine may leave the search to Python, which answers it."""
    async def scenario(client, engine_client) -> None:
        folder, words = "Knowledge Base/Evidence/harbor", ("lantern pilot rope", "lantern pilot", "stone")
        files = [f"{folder}/{name}" for name in ("quay lamp.png", "winch deck.png", "tide film.mp4")]
        sources = files[1:] if chained else files[:1]
        for at, (file, source) in enumerate(zip(files, [*sources, None], strict=False), 51):
            front = {"parent_media": source} if source else {}
            text = file_page(at, f"Scan {at}", words[at - 51], media_type="image", evidence_file=file, **front)
            await asyncio.to_thread(save, vault_root, f"{file}.md", text)
            await settled(vault_root, [f"{file}.md"])
        await embedded(vault_root)
        search = {"query": "lantern pilot rope"}
        assert (await python_search(client, search))["hits"]
        answer = await asyncio.to_thread(engine_search, engine_client, vault_root, search)
        assert answer.status in ("served", "not_served"), answer

    with_vectors(vault_root, engine, tmp_path, monkeypatch, scenario)


# --- Changes that no other test notices ------------------------------------------------------


@BOTH
def test_the_engine_shows_no_picture_that_was_replaced(side):  # noqa: F811
    """A note links a picture that was replaced. An engine that shows it beside the note gives back what the person took
    away."""
    async def run() -> None:
        async with serving() as client:
            cards, search = await album(side, client)
            served, _, _ = await side.ask(client, search)
            assert served.status == "served", served
            assert shown_pictures(served.reply) == [cards[1:]]

    asyncio.run(run())


def test_a_link_that_names_two_pictures_shows_neither(side):  # noqa: F811
    """A note links a picture by its name alone, and two folders hold a picture of that name. An engine that takes one of
    them shows a person a picture that the note may not mean."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            cards = [await keep_picture(side.root, "winch deck.png", 90, "scans"), await keep_picture(side.root, "quay lamp.png", 40)]
            await settled(side.root, cards)
            note = {f"{side.folder}/Lantern album.md": file_page(
                1, "Lantern album", "Zinc folio. [[winch deck.png]] [[quay lamp.png]]", type="insight")}
            await side.write(note)
            search = {"query": "zinc", "types": ["insight"]}
            for shown in (cards, cards[1:]):
                served, oracle, logged = await side.ask(client, search)
                assert served.status == "served", served
                assert shown_pictures(oracle) == [shown]
                assert not difference(served, oracle, logged)
                if shown == cards:
                    await settled(side.root, [await keep_picture(side.root, "winch deck.png", 120, "decks")])

    asyncio.run(run())


@BOTH
def test_a_replaced_film_stops_no_search_with_a_filter(side):  # noqa: F811
    """A film with a kept scene was replaced. The scene is no page of its own any more, so a search for Sources goes on to
    find the others. An engine that still counts the scene leaves every such search to Python."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            film = under(side, "Evidence/harbor/tides.mp4")
            scene = f"{film}.frames/scene-001-t1000ms.jpg"
            await side.write({
                f"{film}.md": file_page(21, "Tide film", "A brass buoy.", media_type="video", evidence_file=film),
                f"{scene}.md": file_page(22, "Tide scene", "A brass buoy at dawn.", media_type="image", parent_media=film,
                                         evidence_file=scene, frame_ts=1.0),
                under(side, "Sources/Articles/Buoy list.md"): file_page(23, "Buoy list", "A brass buoy in the list."),
            })
            search = {"query": "brass buoy", "types": ["source"]}
            served, oracle, _ = await side.ask(client, search)
            assert served.status == "served" and set(titles(served.reply)) == set(titles(oracle)) == {"Tide film", "Buoy list"}
            # The receipt that a correction of the film writes.
            folder = source_corrections.receipt_root(side.root)
            folder.mkdir(parents=True, exist_ok=True)
            old, new = (f"00000000-0000-4000-8000-{at:012d}" for at in (21, 23))
            (folder / f"{old}.json").write_text(json.dumps({
                "version": 1, "old_ref": f"exomem://memory/{old}", "new_ref": f"exomem://memory/{new}",
                "new_path": under(side, "Sources/Articles/Buoy list.md"), "expected_hash": "0" * 64, "reason": "A slip.",
                "timestamp": "2025-02-04T10:00:00Z"}), encoding="utf-8")
            for asked in (search, {"query": "brass buoy", "file_types": ["image"]}, {"query": "brass buoy"}):
                served, oracle, logged = await side.ask(client, asked)
                assert "Tide" not in json.dumps(oracle), "control: Python shows nothing of the film"
                assert served.status == "served", (asked, served)
                assert not difference(served, oracle, logged)

    asyncio.run(run())


@BOTH
def test_a_film_shows_no_scene_that_was_replaced(side):  # noqa: F811
    """A line spoken at one second finds a film, and the hit shows the kept scene nearest to that moment. A person then
    replaces the page of that scene. The hit must go on to the nearest scene that is left, and to none after the last."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            film = under(side, "Evidence/harbor/tides.mp4")
            scenes = [f"{film}.frames/scene-{at:03d}-t{at * at}000ms.jpg" for at in (1, 3)]
            await side.write({
                f"{film}.md": file_page(21, "Tide film", extracted("[00:01] The yawl capsizes.\n[00:20] Applause."),
                                        media_type="video", evidence_file=film),
                **{f"{scene}.md": file_page(at, f"Tide scene {at}", extracted("Spray."), media_type="image", parent_media=film,
                                            evidence_file=scene) for at, scene in enumerate(scenes, 22)}})
            for scene in scenes:
                (side.root / scene).write_bytes(b"")
            folder = source_corrections.receipt_root(side.root)
            folder.mkdir(parents=True, exist_ok=True)
            for replaced, shown in enumerate([*scenes, None]):
                if replaced:
                    (folder / f"00000000-0000-4000-8000-{21 + replaced:012d}.json").write_text("{}", encoding="utf-8")
                served, oracle, logged = await side.ask(client, {"query": "yawl capsizes"})
                assert [hit.get("scene_frame") for hit in oracle["hits"]] == [shown], "control: what Python shows"
                assert served.status == "served", (replaced, served)
                assert not difference(served, oracle, logged)
                released = {record["path"] for record in served.records}
                assert not released & {f"{scene}.md" for scene in scenes[:replaced]}, "no old scene is released"

    asyncio.run(run())


def test_a_change_of_the_captured_types_changes_which_tables_are_searched(side):  # noqa: F811
    """The owner changes which types of page are captured Sources. No page changes with it. An engine that keeps its list
    of tables goes on to answer by the types as they were, and leaves a table out or shows one that is none."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await file_dataset(side, client, "vessels.json", [{"name": "Brigantine Merrow"}])
            now = read_engine_search_state.search_frame_state(side.root)["captured"]
            for captured, found in ((now, ["Evidence: vessels.json"]), ([], []), (now, ["Evidence: vessels.json"])):
                served = await asyncio.to_thread(engine_search, side.engine, side.root, {"query": "merrow"}, captured=captured)
                assert served.status == "served", served
                assert titles(served.reply) == found, captured

    asyncio.run(run())


@pytest.mark.parametrize("older", [False, True], ids=["own-sum", "older-sum"])
def test_half_the_words_of_a_search_are_as_much_as_pythons_sum_says(side, older, monkeypatch):  # noqa: F811
    """Each of two tables holds three of the six words of a search. The words weigh the same, so that is half of the search
    and enough for a hit. Python before 3.12 adds the three up to a little less than half and shows no table. An engine
    with one way to add shows two tables that a Python of the other age does not."""
    def plain(values, start=0):
        return functools.reduce(operator.add, values, start)

    if older:
        for module in (dataset_values, read_engine_search_state):
            monkeypatch.setattr(module, "sum", plain, raising=False)
    read_engine_search_state._constants.cache_clear()
    halves = [] if older or sum([0.1] * 10) != 1.0 else ["Evidence: one.json", "Evidence: two.json"]

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            for name, held in {"one": "heron lantern winch", "two": "barrel copper anchor", "three": "zebra", "four": "yak"}.items():
                await file_dataset(side, client, f"{name}.json", [{"name": held}])
            served, oracle, logged = await side.ask(client, {"query": "heron lantern winch barrel copper anchor"})
            assert sorted(titles(oracle)) == halves, "control: what Python shows"
            assert served.status == "served", served
            assert not difference(served, oracle, logged)

    try:
        asyncio.run(run())
    finally:
        read_engine_search_state._constants.cache_clear()


def test_a_value_in_a_few_of_many_tables_is_found_and_a_common_one_is_not(side):  # noqa: F811
    """With forty tables, a value that three of them hold still names them, and one that four hold names none. An engine
    that counts one table too many says that no table holds the value."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            names = ["Brigantine Merrow"] * 3 + ["Cutter Plover"] * 4 + [f"Tallow Works {at}" for at in range(33)]
            cards = [await filed(side.root, f"voyages {97 * at % 41}.json", [{"vessel": name}]) for at, name in enumerate(names)]
            await settled(side.root, cards)
            for _ in range(4):  # each search brings a part of the tables into the index of dataset values
                await python_search(client, WARMING)
            for query, count in (("merrow", 3), ("plover", 0)):
                served, oracle, logged = await side.ask(client, {"query": query})
                assert len(oracle["hits"]) == count, (query, titles(oracle))
                assert served.status == "served", served
                assert not difference(served, oracle, logged)

    asyncio.run(run())


@BOTH
def test_a_number_as_it_was_asked_comes_before_the_same_number_run_together(side):  # noqa: F811
    """One table holds an account number in groups, as the person types it, and another holds it as one long word. The
    first is the better answer and stands first."""
    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            await file_dataset(side, client, "quay fees.json", [{"account": "EE81 7700 1234 5678 9012"}])
            await file_dataset(side, client, "anchor fees.json", [{"account": "EE817700123456789012"}])
            served, oracle, logged = await side.ask(client, {"query": "EE81 7700 1234 5678 9012"})
            assert titles(oracle) == ["Evidence: quay fees.json", "Evidence: anchor fees.json"]
            assert served.status == "served", served
            assert not difference(served, oracle, logged)

    asyncio.run(run())


@VECTORS
def test_the_vectors_are_read_anew_when_their_file_is_made_anew(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """The file with the vectors is removed and made again, with fewer writes than the old one saw. An engine that takes
    it for an earlier state of the old file answers no search from then on until it is started again."""
    async def scenario(client, engine_client) -> None:
        sidecar = index_paths.sidecar_path(vault_root)
        before = sidecar_store.sidecar_cache_token(sidecar)
        for file in (sidecar, *(sidecar.with_name(sidecar.name + end) for end in ("-wal", "-shm"))):
            file.unlink(missing_ok=True)
        await embedded(vault_root)
        after = sidecar_store.sidecar_cache_token(sidecar)
        assert after[2] != before[2] and 0 < after[1] < before[1], (before, after)
        await asyncio.wait_for(warmed(client, engine_client, vault_root), 40)
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "lantern pilot"})
        assert served.status == "served", served
        assert served.reply["hits"][0]["title"] == "Harbor lantern"

    with_vectors(vault_root, engine, tmp_path, monkeypatch, scenario)


@VECTORS
def test_a_page_is_not_found_by_the_meaning_that_it_no_longer_has(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """A person rewrites a note, and searches for what it said before its new vectors are made. An engine that still ranks
    by the old vectors shows the note first, for words that are not in it."""
    async def scenario(client, engine_client) -> None:
        search = {"query": "kelp", "detail": "full"}
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, search)
        assert served.reply["hits"][0]["title"] == "Tide wall" and "vector_rank" in served.reply["hits"][0]["signals"]
        monkeypatch.setattr(vectors, "drain", lambda *_args, **_options: vectors.Drained(blocked="held by this test"))
        path = f"{INSIGHTS}/Tide wall.md"
        await asyncio.to_thread(save, vault_root, path, file_page(31, "Tide wall", "winter rope anchor.", type="insight", tags=["quay"]))
        await settled(vault_root, [path])
        oracle = await python_search(client, search)
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, search)
        assert served.status == "served", served
        ranked = [[(hit["title"], hit["signals"].get("vector_rank")) for hit in reply["hits"]] for reply in (served.reply, oracle)]
        assert ranked[0] == ranked[1]
        assert ("Tide wall", 1) not in ranked[0] and dict(ranked[0]).get("Tide wall") is None
        # A search that only this note can answer has no vectors to rank by. The engine leaves the answer to Python.
        served = await asyncio.to_thread(engine_search, engine_client, vault_root, {**search, "tags": ["quay"]})
        assert (served.status, served.reason) == ("not_served", "vectors_behind")

    with_vectors(vault_root, engine, tmp_path, monkeypatch, scenario)


# --- The generator ---------------------------------------------------------------------------
#: Values of the invented tables. Some hold signs, digits of an identifier or another script.
VALUES = ("Quill Harbor", "Brigantine Merrow", "Cutter Plover", "Tallow Works", "Zölvarn Kai", "灯台 料金", "winch 7",
          "EE81 7700 1234", "MV-204/b", "2025-02-04", "порт морской", "straße 12", "v1.2", "0.1", "harbor lantern", "the of")
FIELDS = ("vessel", "master", "berth", "account no", "Fee", "seen at", "登録", "notes", "id", "a.b")
WORDS = "harbor tide kelp crane winch barrel lantern quay pilot fee marks boats seven the of".split()


def kept_value(rng: random.Random, deep: int = 1):
    """A value as a table holds it, nested at most three deep."""
    kind = rng.random()
    if deep < 3 and kind < 0.2:
        return {rng.choice(FIELDS): kept_value(rng, deep + 1) for _ in range(rng.randint(0, 4))}
    if deep < 3 and kind < 0.33:
        return [kept_value(rng, deep + 1) for _ in range(rng.randint(0, 4))]
    if kind < 0.66:
        return rng.choice(VALUES)
    if kind < 0.8:
        return " ".join(rng.choices(WORDS, k=rng.choice((1, 3, 9, 60))))
    return rng.choice((None, True, False, 0, 7, -0.0, 0.1, 1e3, 1e22, 12.5, "", "a\nb\tc", "[[Quay bell]]", 20250204))


def leaves(value):
    """Every text of a table that a person may search for."""
    if isinstance(value, dict | list):
        for below in value.values() if isinstance(value, dict) else value:
            yield from leaves(below)
    elif value not in (None, ""):
        yield str(value)


class Changes:
    """Random changes of one vault: each leaves the engine something kept that no longer holds."""

    def __init__(self, side: Side, client, rng: random.Random, tally: Tally) -> None:  # noqa: F811
        self.side, self.client, self.rng, self.tally = side, client, rng, tally
        self.titles: dict[str, str] = {}
        self.sources: list[str] = []
        self.cards: list[str] = []
        self.values: list[str] = [*VALUES]
        self.collection = under(side, SIGHTINGS.removeprefix("Knowledge Base/"))
        self.counted = self.at = 0

    async def table(self) -> None:
        rows = [{field: kept_value(self.rng) for field in self.rng.sample(FIELDS, self.rng.randint(1, 5))}
                for _ in range(self.rng.choice((1, 2, 5)))]
        self.values += leaves(rows)
        self.cards.append(await filed(self.side.root, f"voyages {self.at}.json", rows))
        await settled(self.side.root, self.cards[-1:])

    async def card(self) -> None:
        if not self.cards:
            return await self.table()
        path = self.rng.choice(self.cards)
        field, value = self.rng.choice((("type", "insight"), ("inspection_status", "failed"), ("title", "Tallow ledger")))
        text = (self.side.root / path).read_text(encoding="utf-8")
        await self.side.write({path: re.sub(rf"\n{field}: .*", f"\n{field}: {value}", text, count=1)})

    async def source(self) -> None:
        title = f"{self.rng.choice(('Quay hearing', 'Pilot talk', 'Fee ledger'))} {self.at}"
        text = f"{' '.join(self.rng.choices(WORDS, k=self.rng.choice((4, 15, 60))))}. {self.rng.choice(VALUES)}"
        kept = await call(self.client, "save_source", {"title": title, "source_kind": "session", "content": text})
        self.sources.append(kept["path"])
        self.titles[kept["path"]] = title

    async def correction(self) -> None:
        if not self.sources:
            return await self.source()
        title, old = f"Lantern fee {self.at}", self.sources.pop(self.rng.randrange(len(self.sources)))
        new = await replace(self.client, old, title, " ".join(self.rng.choices(WORDS, k=12)))
        self.sources.append(new)
        self.titles[new] = title  # the old page stays in `titles`, so that later pages and searches still name it
        self.tally.outcomes["corrected"] += 1

    async def row(self) -> None:
        if not self.sources:
            return await self.source()
        if not self.counted:
            await call(self.client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": self.collection, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
        self.counted += 1
        page = await call(self.client, "read_page", {"page": self.rng.choice(self.sources)})
        await call(self.client, "add_record", {"collection": self.collection, "why": "An invented sighting.", "item": {
            "label": f"{self.rng.choice(WORDS)} {self.at}", "page": page["ref"]}})

    async def note(self, status: str | None = None) -> None:
        rng = self.rng
        title = f"{rng.choice(('Winch rota', 'Quay bell', 'Harbor plan', 'Tide table'))} {rng.randint(1, 3)}"
        path, linked_title = rng.choice([*self.titles.items()] or [("Nowhere.md", "Nowhere")])
        links = (f"[[{path.removesuffix('.md')}]]", f"[[{linked_title}]]")
        front = {"type": rng.choice(("insight", "pattern")), "status": status or rng.choice(("active", "superseded", "draft"))}
        if front["status"] == "superseded":
            front["superseded_by"] = [rng.choice(links)]
        text = (f"{' '.join(rng.choices(WORDS, k=rng.choice((3, 12, 60))))} {links[0]} {rng.choice(VALUES)}.\n\n"
                f"## Relations\n\n- {rng.choice(('supports', 'contradicts', 'depends on'))}: {links[1]}\n")
        path = f"{self.side.folder}/{title}.md"
        await self.side.write({path: file_page(rng.randint(1, 10 ** 6), title, text, **front)})
        self.titles[path] = title

    async def change(self) -> None:
        self.at += 1
        await self.rng.choice((self.table, self.card, self.source, self.correction, self.row, self.note, self.note))()

    def search(self) -> dict:
        rng = self.rng
        value, words = rng.choice(self.values), rng.choices(WORDS, k=rng.choice((1, 2, 4)))
        title = rng.choice([*self.titles.values()] or VALUES)
        query = rng.choice((value, value, f"{value} {rng.choice(self.values)}", f"{value} {words[0]}", " ".join(words), title,
                            f"{title} {value}", f"latest {title}", value.upper(), value[:len(value) // 2 + 1]))[:250]
        args = {"query": query, "options": {"rerank": False}}
        if rng.random() < 0.35:
            args["limit"] = rng.choice((1, 2, 3, 100))
        if rng.random() < 0.4:
            args["detail"] = "full"
        if rng.random() < 0.2:
            args["types"] = [rng.choice(("source", "insight"))]
        if rng.random() < 0.2:
            args["options"]["scope"] = "vault"
        return args


@BOTH
def test_generated_tables_corrections_and_rows_agree(side, monkeypatch):  # noqa: F811
    """A short run from a fixed seed. Each difference prints its search. A person who files tables, corrects Sources and
    records rows gets the same answer from both sides after every change."""
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # the citations read what it holds
    tally = Tally()

    async def run() -> None:
        async with serving() as client:
            await side.begin(client)
            until = time.monotonic() + 30
            changes = Changes(side, client, random.Random(20251103), tally)
            for step in (changes.source, changes.table, changes.correction, changes.row, lambda: changes.note("superseded")):
                changes.at += 1
                await step()
            # The first round asks for each kind of hit, so that a slow machine compares them all as well.
            asked = [{"query": query, "options": {"rerank": False}} for query in (
                [*changes.titles.values()][-1], *(changes.titles[path] for path in changes.sources), *changes.values[len(VALUES):][:4])]
            for _round in range(7):
                await settled(side.root, [])
                await python_search(client, WARMING)  # brings the index of dataset values up to date
                await (linked(side.root) if changes.counted else asyncio.to_thread(find.await_query_resolver_build, side.root, 60))
                for args in (*asked, *(changes.search() for _ in range(8))):
                    served, oracle, logged = await side.ask(client, args)
                    tally.requests += 1
                    tally.outcomes[f"{served.status}:{served.reason}"] += 1
                    if served.status == "served":
                        for hit in served.reply["hits"]:
                            tally.outcomes.update({"table": "id" not in hit} | {name: name in hit for name in ("cited_by", "superseded_by")})
                        if found := difference(served, oracle, logged):
                            tally.found.append({"args": args, "difference": found})
                asked = []
                if time.monotonic() > until:
                    break
                for _ in range(changes.rng.choice((1, 1, 2, 4))):
                    await changes.change()

    asyncio.run(run())
    assert not tally.found, json.dumps(tally.found[0], indent=1, ensure_ascii=False)
    # Each kind of hit that this generator is for was served and compared.
    assert tally.outcomes["served:None"] > 20, tally.outcomes
    assert all(tally.outcomes[kind] for kind in ("table", "cited_by", "superseded_by", "corrected")), tally.outcomes
