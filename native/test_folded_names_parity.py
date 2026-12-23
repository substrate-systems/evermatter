"""Compare searches and recalls over pages whose names hold letters beyond ASCII with Python's.

Python folds the case of a name by Unicode's table, so ``[[GROSSE FRACHTLISTE]]`` names the file ``Große Frachtliste.md``,
and it composes a decomposed name first. A side that folds ASCII alone finds no page for such a link: a hit then keeps a
stale name, and a replaced note stands without the page that replaced it.

``PYTHONPATH=tests pytest -p conftest native/test_folded_names_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest
from _public_call import public_call

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

import test_recall_parity as harness  # noqa: E402
from test_recall_parity import (  # noqa: E402
    NOTES,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)
from test_recall_work_parity import page  # noqa: E402
from test_search_parity import (  # noqa: E402
    FOLDER,
    PAGES,
    engine_search,
    entity_page,
    file_page,
    logged_searches,
    python_search,
    same_search,
    save,
    serving,
    settled,
)

from evermatter import read_engine_client  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402
from evermatter.vault_store import importer  # noqa: E402

pytestmark = [pytest.mark.timeout(550), pytest.mark.parametrize("engine", [1 << 30], indirect=True)]


def apart(text: str) -> str:
    """The same text with each accent as a character of its own."""
    return unicodedata.normalize("NFD", text)


#: Each file name with its title, and a link to it in another case or form. A dotless i is another letter, so the last
#: link names no page.
LISTE, CAFE, DEFTER, ZOLL, BOJE = (
    "Große Frachtliste", "CAFÉ Überfahrt", "İskele defteri", "Straßen/Zollregel Süd", apart("Müde Boje"))
NAMED = {
    LISTE: ("Frachtliste für den Kai", "GROSSE FRACHTLISTE"),
    CAFE: (apart("Überfahrt zum Café"), apart("café überfahrt")),
    DEFTER: ("İskele kaydı", "i\u0307skele DEFTERI"),
    ZOLL: ("Zollregel für Straßen", "STRASSEN/zollregel SÜD"),
    BOJE: ("Boje im Nebel", "MÜDE boje"),
}
LINKS = {"heron": LISTE, "plover": CAFE, "curlew": DEFTER, "dunlin": ZOLL, "avocet": BOJE}
PEOPLE = {
    "Knowledge Base/Entities/People/Jürgen Groß.md": entity_page(
        701, "Jürgen Groß", aliases=["Jürgen", apart("Jörg Groß")], relationship="colleague", affiliation="GROSSE WERFT"),
    "Knowledge Base/Entities/Organizations/Große Werft.md": entity_page(
        702, "Große Werft", "organization", relationship="supplier"),
}
ASKED = (
    *LINKS, "wigeon", "große frachtliste", "GROSSE FRACHTLISTE", apart("café überfahrt"), "CAFÉ ÜBERFAHRT", "İSKELE kaydı",
    "iskele kaydi", "strassen zollregel", "STRAẞEN süd", apart("müde boje"), "the colleague JÜRGEN GROSS",
    apart("colleague Jürgen Groß"), "colleague at the große werft", "supplier GROSSE WERFT", "the colleague jörg groß",
)


#: Pages that a person put into a folder whose name is another spelling of one that a rule knows: where text is kept as
#: it came, and where the rows of a collection are.
KIT = "---\nname: {0}-kit\ndescription: Someone else's kit.\n---\n\n# Kit\n\nThe {0} came with this kit.\n"
SPELLED = {
    "fulmar": "EVIDENCE/fulmar kit/SKILL.md",
    "petrel": "RECORDS/Petrel list/petrel sight.md", "merlin": "Record\u017f/Merlin list/merlin sight.md",
    "whimbrel": "\uff32ecords/Whimbrel list/whimbrel sight.md", "phalarope": "R\u00e9cords/phalarope sight.md",
}
PLACED = {f"Knowledge Base/{path}": KIT.format(bird) if path.endswith("SKILL.md") else file_page(
    at, f"{bird} sight".capitalize(), f"A {bird} sat on the pier.") for at, (bird, path) in enumerate(SPELLED.items(), 750)}
#: The store takes these folders for a collection's and holds none of their pages.
ROWS = {path: text for path, text in PLACED.items() if any(bird in path for bird in ("petrel", "merlin", "whimbrel"))}
HELD = {path: text for path, text in PLACED.items() if path not in ROWS}
#: A page of a type that names the folder of its kind, with the long s that only a case fold takes for an s.
TOOL = {"Knowledge Base/Entities/Libraries/Kelp Wire.md": entity_page(770, "Kelp Wire", "Librarie\u017f")}
#: A comment that is no note of where a text came from, by the letter i that it lacks. Its link counts, so the page shows
#: the same words and links on both sides.
MARKED = {f"{FOLDER}/godwit watch.md": file_page(
    771, "Godwit watch", f"The godwit flew over [[{LISTE}]]. <!-- exomem-or\u0131g\u0131n [[{BOJE}]] -->")}


def placed(root: Path, pages: dict[str, str]) -> None:
    """Put the pages into their folders as a person does, beside the store, whose watcher then sees them."""
    for path, text in pages.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    importer.Importer(root).import_paths(list(pages))


def written(root: Path) -> None:
    """Wait for the files of the pages, which the names of the links are read from. The store keeps a page of a folder in
    another spelling and never writes its file."""
    waits = "SELECT 1 FROM store_projection_queue WHERE instr(path, '/EVIDENCE/') = 0"
    for _ in range(600):
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            if store.execute(waits).fetchone() is None:
                return
        time.sleep(0.1)
    raise AssertionError("the store did not write the files of the pages")


def left_to_python(query: str) -> bool:
    """Whether the engine refuses the words: an accent of its own, or a capital whose lower case is two characters."""
    return "İ" in query or any(map(unicodedata.combining, query))


def test_a_search_folds_the_names_of_pages_as_python_does(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """Catches a link that stays as it was written because its page was not found, and a word or a person's name that is
    found in one spelling only."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    log = tmp_path / "log" / "queries.jsonl"
    pages = PEOPLE | {
        f"{FOLDER}/{name}.md": file_page(at, title, "A page of the harbor register.")
        for at, (name, (title, _)) in enumerate(NAMED.items(), 710)
    } | {
        f"{FOLDER}/{bird} watch.md": file_page(at, f"{bird} watch".capitalize(), f"The {bird} flew over [[{NAMED[name][1]}]].")
        for at, (bird, name) in enumerate(LINKS.items(), 720)
    } | {f"{FOLDER}/wigeon watch.md": file_page(730, "Wigeon watch", "The wigeon flew over [[\u0131skele defteri]].")}

    async def scenario():
        async with serving() as client:
            # The first write through the service makes the index of pending writes, which the engine asks.
            await client.call_tool(*public_call(*PAGES[0]))
            for path, text in pages.items():
                await asyncio.to_thread(save, vault_root, path, text)
            await settled(vault_root, pages)
            for _ in range(600):  # a running service reads the hub pages beside the first search
                if "referents" in await python_search(client, {"query": ASKED[-1]}):
                    break
                await asyncio.sleep(0.1)
            wrong, replies = {}, {}
            for query in ASKED:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": query})
                before = len(logged_searches(log))
                oracle = replies[query] = await python_search(client, {"query": query})
                [row] = logged_searches(log)[before:]
                if left_to_python(query):
                    if (served.reason, served.reply) != ("args_unported", None):
                        wrong[query] = f"answered or refused for another reason: {served}"[:1500]
                    continue
                try:
                    same_search(oracle, served, row, query)
                except AssertionError as error:
                    wrong[query] = f"{served.reason} {error}"[:1500]
            assert not wrong, "\n\n".join(f"{query}: {error}" for query, error in wrong.items())
            for bird, name in LINKS.items():
                [excerpt] = [hit["excerpt"] for hit in replies[bird]["hits"] if hit["title"] == f"{bird} watch".capitalize()]
                assert f"[[{NAMED[name][0]}]]" in excerpt, (excerpt, "control: Python finds the page of the link")
            assert "[[\u0131skele defteri]]" in json.dumps(replies["wigeon"], ensure_ascii=False)
            assert sum("referents" in reply for reply in replies.values()) >= 4, replies

    asyncio.run(scenario())


def test_a_folder_in_another_spelling_is_the_same_folder(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """Catches a row of a collection that a hit shows as a page, a kit from someone else that it calls a skill of the
    owner, a tool that no question for a tool finds, and a comment that hides a link on one side alone."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    log = tmp_path / "log" / "queries.jsonl"
    named = f"{FOLDER}/{LISTE}.md", f"{FOLDER}/{BOJE}.md"
    saved = {path: file_page(at, f"Page {at}", "A page of the harbor register.") for at, path in enumerate(named, 780)}
    saved |= TOOL | MARKED | HELD

    async def scenario():
        async with serving() as client:
            await client.call_tool(*public_call(*PAGES[0]))
            await asyncio.to_thread(placed, vault_root, ROWS)
            for path, text in saved.items():
                await asyncio.to_thread(save, vault_root, path, text)
            await asyncio.to_thread(written, vault_root)
            await settled(vault_root, saved, files=False)
            for _ in range(600):
                if "referents" in await python_search(client, {"query": "which tool is Kelp Wire"}):
                    break
                await asyncio.sleep(0.1)
            wrong, refused, found = {}, {}, {}
            known = "Kelp Wire", "godwit", "pages of the harbor register"
            for query in (*SPELLED, *known, "kelp kit ton\u0131ght", "which tool is Kelp Wire"):
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": query})
                before = len(logged_searches(log))
                oracle = await python_search(client, {"query": query})
                [row] = logged_searches(log)[before:]
                found[query] = len(oracle["hits"])
                if served.reason:
                    refused[query] = served.reason
                    continue
                try:
                    same_search(oracle, served, row, query)
                except AssertionError as error:
                    wrong[query] = str(error)[:1500]
            print(refused, found)
            assert not wrong, "\n\n".join(f"{query}: {error}" for query, error in wrong.items())
            # Recall and the store disagree on a folder in wide letters, and the matcher of the words that ask for recent
            # pages takes no dotless i for an i. The store never writes the file of a page whose folder stands on disk in
            # another spelling. The engine leaves all three to Python.
            assert refused == {
                "fulmar": "projection_behind", "whimbrel": "page_unported", "kelp kit ton\u0131ght": "args_unported",
            }, refused
            missing = [query for query in ("fulmar", "phalarope", *known) if not found[query]]
            assert not missing and "referents" in oracle, f"Python finds nothing for {missing} in {found}"

    asyncio.run(scenario())


def test_a_replaced_source_stays_silent_under_each_spelling_of_its_name(vault_root, engine):  # noqa: F811
    """A person replaces a Source to take words back, and older pages link to it in capitals or decomposed. The engine
    must not show its title through such a link."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    told = "Straßenzoll wie zuerst"

    async def scenario():
        async with serving() as client:
            async def tool(name: str, args: dict) -> dict:
                reply = (await client.call_tool(name, args, raise_on_error=False)).structured_content
                assert "error" not in reply, reply
                return reply

            async def asked(query: str) -> str:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": query})
                assert served.reason is None, (query, served)
                return json.dumps(served.reply, ensure_ascii=False)

            first = await tool("save_source", {
                "title": told, "source_kind": "session", "content": "The toll is twelve marks. Paid to the pilot."})
            old = await tool("read_page", {"page": first["path"]})
            stem = first["path"].removesuffix(".md")
            links = {"heron": stem.casefold(), "plover": apart(stem.rpartition("/")[2]).upper()}
            for at, (bird, link) in enumerate(links.items(), 740):  # an excerpt ends 100 characters after the word
                await asyncio.to_thread(save, vault_root, f"{FOLDER}/{bird} watch.md", file_page(
                    at, f"Watch {at}", f"The {bird} flew over [[{link}]]."))
            await settled(vault_root, [first["path"], *(f"{FOLDER}/{bird} watch.md" for bird in links)])
            for bird in links:
                reply = await asked(bird)
                assert f"[[{told}]]" in reply, (reply, "control: the link names the Source")
            second = await tool("save_source", {
                "title": "Straßenzoll am Kai", "source_kind": "session", "content": "The toll is ten marks.",
                "options": {"correction": {
                    "supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "It was ten."}}})
            await settled(vault_root, [first["path"], second["path"]])
            for query in (*links, "toll marks", "straßenzoll", "STRASSENZOLL zuerst", "STRAẞENZOLL"):
                assert told not in await asked(query), query

    asyncio.run(scenario())


def test_a_recall_names_the_page_that_replaced_a_note_in_each_spelling(
    vault_root, engine, tmp_path, packets,  # noqa: F811
):
    """Catches a replaced note that a recall shows without the page that replaced it, because the note names that page in
    capitals or decomposed."""
    old = {
        "Alte Frachtliste": ("The old cargo list names four crates.", LISTE),
        "Früheres Café": ("The earlier crossing left at noon.", CAFE),
        "Eski iskele": ("The old pier book lists nine boats.", DEFTER),
        "Alte Zollregel": ("The old toll was two marks.", ZOLL),
        apart("Frühere Boje"): ("The earlier buoy was red.", BOJE),
    }
    pages = {f"{NOTES}/{name}.md": page(title, "A page of the harbour register.\n") for name, (title, _) in NAMED.items()} | {
        f"{NOTES}/old-note-{at}.md": page(
            title, f"{body}\n", status="superseded", superseded_by=json.dumps(f"[[{NAMED[name][1]}]]", ensure_ascii=False))
        for at, (title, (body, name)) in enumerate(old.items())
    } | {f"{NOTES}/old-note-9.md": page(
        "Eski defter", "The old rope book lists six ropes.\n", status="superseded", superseded_by='"[[\u0131skele defteri]]"')}
    turns = (
        "alte frachtliste for the crates", "ALTE FRACHTLISTE", apart("früheres café at noon"), "FRÜHERES CAFÉ",
        "eski iskele for the boats", "alte zollregel in marks", "frühere boje in red", "eski defter for the ropes",
        "GROSSE frachtliste für den kai", "İskele kaydı", "zollregel für STRASSEN",
    )
    served = same_parts(vault_root, engine, tmp_path, packets, pages, turns, files=True)
    leads = [lead for packet in served for lead in packet["task_context"]["candidates"]]
    marked = {lead["title"]: lead.get("successor_ref") for lead in leads if lead.get("current") is False and "title" in lead}
    expected = {title: f"{NOTES}/{name}.md" for title, (_, name) in old.items()} | {"Eski defter": None}
    assert marked == expected, "control: Python names each of these pages"


def test_a_recall_knows_a_folder_in_another_spelling(vault_root, engine, tmp_path, packets, monkeypatch):  # noqa: F811
    """Catches a row of a collection that a recall shows as a page of its own, and a comment whose link it leaves out."""
    seeded = harness.seed

    def seed(root: Path, pages: dict[str, str]) -> list[str]:
        placed(root, {path: text for path, text in ROWS.items() if "whimbrel" not in path})
        saved = seeded(root, pages)
        written(root)
        return saved

    monkeypatch.setattr(harness, "seed", seed)
    named = {f"{FOLDER}/{name}.md": file_page(at, f"Page {at}", "A page of the harbor register.")
             for at, name in enumerate((LISTE, BOJE), 780)}
    turns = [f"what sat on the pier, the {bird} sight or the {bird} kit" for bird in SPELLED if bird != "whimbrel"]
    same_parts(vault_root, engine, tmp_path, packets, TOOL | MARKED | HELD | named, (
        *turns, "Kelp Wire", "godwit watch over the harbor"))
