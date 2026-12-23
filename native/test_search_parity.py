"""Search through Python and through the built read engine at one store revision, and compare the replies.

Python is the oracle, as in ``test_read_page_parity``, whose vault, frame and engine this file uses. The searches
are the scoreboard's own, over its fixture, and a few that rank by a link, a date and a title. Each one that the
engine does not serve must be refused with its named reason, so that a new refusal shows here.

``PYTHONPATH=tests pytest -p conftest native/test_search_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import dataclasses
import io
import json
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from difflib import unified_diff
from pathlib import Path

import pytest
from _public_call import public_call
from fastmcp import Client

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_read_page_parity import (  # noqa: E402
    NORMALISED,
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    underived,
    vault_root,  # noqa: F401
)

from benchmarks.read_conformance import cases, fixtures  # noqa: E402
from evermatter import (  # noqa: E402
    bm25,
    capabilities,
    extraction_parts,
    find,
    kbdir,
    preserve,
    ranking_config,
    read_engine_client,
    read_engine_search_state,
    semantic_contract,
    server_transfer,
)
from evermatter import server as server_module  # noqa: E402
from evermatter.collection_store import capability, connection  # noqa: E402
from evermatter.vault_store import derivation, mode, projector, rederive  # noqa: E402

pytestmark = pytest.mark.timeout(400)

BENCHMARK = REPOSITORY / "benchmarks" / "read_conformance"
VECTORS = REPOSITORY / "native" / "read-engine" / "src" / "search" / "word_vectors.txt"

#: The scoreboard's searches that Python answers for now, each with the engine's reason.
REFUSED = {
    "search-empty-query": "args_unported",
    "search-no-arguments": "args_unported",
    "search-by-type": "args_unported",
    "search-by-tag": "args_unported",
    "search-by-project": "args_unported",
    "search-limit-zero": "args_unported",
    "search-deep": "args_unported",
    "search-junk-continuation": "args_unported",
    "search-unknown-option": "args_unported",
    "search-metadata-filter": "args_unported",
}

#: Pages that the fixture has no like of: one that only a link reaches, one with a status, one without a type.
PAGES = (
    ("create_note", {"title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
                     "content": "Stones were measured twice.\n\n## Observations\n- [finding] The wall holds #stone"}),
    ("create_note", {"title": "Kelp census", "type": "insight",
                     "content": "Kelp was counted. See [[Breakwater survey]].\n\n## Observations\n- [finding] Kelp grew #kelp"}),
)
SAVED = {
    "Paused kelp plan.md": "---\ntype: insight\ntitle: Paused kelp plan\nstatus: draft\nupdated: 2025-02-03\n---\n\n"
                           "# Paused kelp plan\n\nThe kelp plan waits.\n",
    "Loose kelp page.md": "# Loose kelp page\n\nA page that states no type. Kelp again, counted.\n",
}
#: Searches beyond the scoreboard's: by a link, by a date word, by a relation word, by a phrase, by many words. The
#: phrase and the relation word give the lanes other weights, and `counted grew` puts a page that only a link reaches
#: beside one that only its words reach, so a weight on the wrong lane changes their order.
SEARCHES = (
    '"kelp" counted grew', "links kelp counted grew",
    "kelp census", "kelp", "latest kelp census", "links to the kelp census", '"kelp plan"', "KELPS counted twice",
    "the kelp plan waits for the harbor tide to turn at noon", "stones", "what is a the of", "kelp-plan", "k",
)


@asynccontextmanager
async def serving():
    """A client of the service, within the surface that the service binds to each call, as the door asks the engine."""
    server = server_module.build_server(require_auth=False)
    surface = next(filter(None, (getattr(ware, "surface_descriptor", None) for ware in server.middleware)))
    async with Client(server) as client:
        with capabilities.active_surface(surface):
            yield client


async def python_search(client, args: dict) -> dict:
    result = await client.call_tool(*public_call("search_memory", args), raise_on_error=False)
    # The MCP library wraps a reply whose schema names no object, as the scoreboard also undoes.
    reply = result.structured_content.get("result", result.structured_content)
    return {key: value for key, value in reply.items() if key not in NORMALISED}


def engine_search(engine_client, root: Path, args: dict, **search) -> read_engine_client.EngineReply:
    """Ask the engine as the door will. ``search`` replaces members of the frame's ``state.search``."""
    frame = owner_frame(root)
    state = frame["state"]["search"] = {**read_engine_search_state.search_frame_state(root), **search}
    # The derived files that the state names are granted with the store's own.
    folder = Path(frame["store"]["root"])
    vectors, images = (state[name] or {} for name in ("vectors", "images"))
    for name in (vectors and vectors["sidecar"]["file"], images.get("file"), state["values"]["file"]):
        if name and (folder / name).exists():
            frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
    return engine_client.request("search", args, **frame)


def logged_searches(log: Path) -> list[dict]:
    """What the worker recorded of each search, without the writer's own stamps."""
    stamps = {"ts", "ts_utc", "outcome", "error_code", "duration_ms", "request_id", "session_id", "timings"}
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return [{key: value for key, value in row.items() if key not in stamps} for row in rows]


def same_search(oracle: dict, served: read_engine_client.EngineReply, logged: dict, shape: str) -> None:
    assert (served.status, served.reason) == ("served", None), (shape, oracle)
    # The order of the fields and the type of each value are part of the reply, so the texts are compared.
    ours, theirs = (json.dumps(reply, indent=1).splitlines() for reply in (served.reply, oracle))
    difference = "\n".join(unified_diff(theirs, ours, "python", "engine", n=1, lineterm=""))
    assert not difference, f"{shape}\n{difference}"
    # The door releases each page that the reply names by its record: one without it would leave unchecked.
    released, shown = [], [row["path"] for row in logged["top_k"]]
    for path, hit in zip(shown, oracle["hits"], strict=True):
        if "graph" in hit and hit["graph"]["seed"] not in shown:
            released.append((hit["graph"]["seed"], hit["graph"]))
        released += [(picture["path"], picture) for picture in hit.get("pictures", [])] + [(path, hit)]
    named = oracle.get("referents", {})
    released += [(entity["path"], entity) for entity in [*named.get("resolved", []), *named.get("candidates", [])]]
    assert [(record["path"], json.loads(record["fragment"])) for record in served.records] == released, shape
    # Later ranking reads this row, so a wrong one changes what the owner finds next.
    [intent] = served.intents
    expected = {"kind": "query_log", **logged}
    assert {key: (intent.get(key), expected.get(key)) for key in intent | expected
            if intent.get(key) != expected.get(key)} == {}, shape


#: Where the pages of files are kept in this vault, and an id for each.
KEPT = "Knowledge Base/Evidence/harbor"
FOLDER = "Knowledge Base/Notes/Insights"


def file_page(at: int, title: str, body: str, **front) -> str:
    """A page that stands for a file, as an upload writes it."""
    fields = {"type": "source", "exomem_id": f"00000000-0000-4000-8000-{at:012d}", "title": title,
              "updated": "2025-02-04", **front}
    return "".join(["---\n", *(f"{key}: {json.dumps(value)}\n" for key, value in fields.items()), "---\n\n",
                    f"# {title}\n\n{body}\n"])


def extracted(text: str, withheld: str = "") -> str:
    """The sections of an extraction: its text, the words it is unsure of, and what the author added."""
    unsure = f"{preserve.SIDECAR_LOW_CONFIDENCE_SENTINEL}\n## Low confidence\n\n{withheld}\n\n" if withheld else ""
    return (f"{preserve._EXTRACTED_HEADING}\n\n{text}\n\n{unsure}"
            f"{preserve.SIDECAR_PRESERVED_NOTES_SENTINEL}\n\nKept by the harbor office.\n")


#: A page whose links mean what its units and the vault's relations make of them: an ended unit's, a living unit's, one
#: under a heading that opens no unit, a line's own, one without a colon that names no relation, and two of the page's.
WINCH = """---
type: insight
title: Winch notes
updated: 2025-02-07
---

# Winch notes

The winch is oiled each spring.

## Decision
- id: oil
- until: 2024-03-01
- relations: supports: [[Grey shed]]

The winch oil is changed.

## Open question
- id: rope
- relations: supports: [[Red shed]]

Does the winch rope hold?

## Weather
- id: calm
- relations: supports: [[Blue shed]]

Calm.

- shelters: [[Green shed]]
- beside [[Yellow shed]]

## Relations
- core.refines [[White shed]]
- vault.moors [[Black shed]]
"""
SHEDS = ("Grey", "Red", "Blue", "Green", "Yellow", "White", "Black")


def kept_pages() -> dict[str, str]:
    """Pictures and their labels, documents and their passages, a video's frame, and the parts of a long text."""
    picture = {"media_type": "image", "ocr_confidence": 41.5}
    long = " ".join(f"caf\u00e9 line {at} of the wall report." if at != 260 else "Mortar crumbles." for at in range(420))
    log = f"{KEPT}/papers/long-log.pdf"
    pages = {
        f"{KEPT}/scans/tide-table.png.md": file_page(
            1, "Tide table", extracted("Kelp moves at low water.\nPier caf\u00e9.", "ke1p rnoves garbled"),
            evidence_file=f"{KEPT}/scans/tide-table.png", capture_date="2024-07-14", capture_date_source="exif",
            capture_time="2024-07-14T18:02:59+03:00", **picture),
        f"{KEPT}/scans/pier.png.md": file_page(
            2, "Pier", extracted("Planks of the pier."), evidence_file=f"{KEPT}/scans/pier.png",
            capture_time="2023-01-02 06:05", **picture),
        f"{KEPT}/buoy.png.md": file_page(
            3, "Buoy", "A picture without text.", evidence_file=f"{KEPT}/buoy.png", capture_date="2022-12-31",
            capture_time="2023-01-01T00:10:00Z", **picture),
        f"{KEPT}/mole.png.md": file_page(4, "Mole", "Stones.", evidence_file=f"{KEPT}/mole.png", **picture),
        f"{KEPT}/papers/wall-report.pdf.md": file_page(
            5, "Wall report", extracted(long), media_type="document", evidence_file=f"{KEPT}/papers/wall-report.pdf"),
        f"{KEPT}/papers/earlier-reading.md": file_page(
            6, "Earlier reading", extracted("The earlier reading of the gauge.", "gau9e garbled"), ocr_confidence=30),
        f"{KEPT}/video/crossing.mp4.md": file_page(
            7, "Crossing", "The ferry crosses.", media_type="video", evidence_file=f"{KEPT}/video/crossing.mp4"),
        f"{KEPT}/video/crossing.mp4.frame-1.png.md": file_page(
            8, "Crossing at one second", extracted("Ferry and gulls."), parent_media=f"{KEPT}/video/crossing.mp4",
            evidence_file=f"{KEPT}/video/crossing.mp4.frame-1.png", frame_ts=1.0, **picture),
        f"{log}.md": file_page(
            9, "Long log", extracted("The watch began at the lighthouse."), media_type="document", evidence_file=log,
            extraction_parts=2, next_part=".long-log.pdf.parts/part-02.md"),
        f"{FOLDER}/Harbor album.md": "---\ntype: insight\ntitle: Harbor album\nupdated: 2025-02-05\n---\n\n# Harbor album\n\n"
                                     "An album: [[tide-table.png|the table]], [[Evidence/harbor/scans/pier.png#top]], "
                                     "[[Kelp census]], [[No such page]], [[No s\u00fcch page]], [[pier.png]], [[buoy.png]], [[mole.png]].\n",
        f"{FOLDER}/Second album.md": "# Second album\n\nAnother album: [[mole.png]] and [[Harbor album]].\n",
        f"{FOLDER}/Ferry times.md": "---\ntype: insight\ntitle: Ferry times\nupdated: 2025-02-06\n---\n\n# Ferry times\n\n"
                                    "The ferry leaves at noon. The ferry returns at dusk.\n",
        # Words of a script that the engine does not read stand before the word that the query matches by its stem.
        f"{FOLDER}/Barges.md": "# Barges\n\n\u041f\u0430\u0440\u043e\u043c \u0436\u0434\u0451\u0442. The barges drifted.\n",
    }
    pages[f"{FOLDER}/Winch notes.md"] = WINCH
    # Another editor's line ends, among them one in the words that the excerpt shows.
    pages[f"{FOLDER}/Rope list.md"] = (
        "---\r\ntype: insight\r\ntitle: Rope list\r\n---\r\n\r\n# Rope list\r\n\r\n- A hawser\r\n- A bowline\rand a hitch\r\n")
    for shed in SHEDS:
        pages[f"{FOLDER}/{shed} shed.md"] = f"---\ntype: insight\ntitle: {shed} shed\n---\n\n# {shed} shed\n\nBoards.\n"
    for number, text in ((2, "The lighthouse keeper slept."), (3, "Leftover driftwood.")):
        pages[f"{KEPT}/papers/.long-log.pdf.parts/part-{number:02d}.md"] = extraction_parts.render_part(
            artifact_name="long-log.pdf", source_name="long-log.pdf.md", inherited={"type": "source"}, number=number,
            total=2, text=text, next_link=None, exomem_id=f"00000000-0000-4000-8000-{100 + number:012d}",
            date_iso="2025-02-04")
    return pages


CARGO = """---
type: collection
exomem_id: 00000000-0000-4000-8000-000000000050
title: Cargo sightings
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
view_mode: summary
storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [label]
  fields:
    label: {type: string, required: true}
    page: {type: link}
---

# Cargo sightings

Crates that crossed the harbor.
"""

#: Searches over those pages, each with the engine's reason when Python answers it.
KEPT_SEARCHES = (
    ({"query": "tide table"}, None),
    # An agent that rules out a rerank asks for the ranking the engine gives; the log keeps its choice.
    ({"query": "low water kelp", "options": {"rerank": False}}, None),
    ({"query": "low water kelp"}, None),
    ({"query": "garbled"}, None),
    ({"query": "hawser bowline"}, None),
    ({"query": "pier planks"}, None),
    ({"query": "buoy"}, None),
    ({"query": "album"}, None),
    ({"query": "mortar crumbling"}, None),
    ({"query": "caf\u00e9 260"}, None),
    ({"query": "earlier gauge"}, None),
    ({"query": "ferry", "limit": 1}, None),
    ({"query": "ferry"}, "page_unported"),
    ({"query": "leftover driftwood"}, None),
    ({"query": "lighthouse keeper"}, "page_unported"),
    # A frame matches, and its video, which holds no word of the query, is the hit.
    ({"query": "harbor deliveries"}, "page_unported"),
    ({"query": "winch oiled spring"}, None),
    ({"query": "barge drifting"}, None),
    ({"query": "boards red shed"}, None),
    ({"query": "cargo crates"}, None),
    ({"query": "breakwater survey"}, "citations"),
    ({"query": "EE81 7700 1234"}, "dataset_values"),
)


def unprojected(root: Path) -> bool:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT 1 FROM store_projection_queue").fetchone() is not None


async def settled(root: Path, paths, files: bool = True) -> None:
    """Wait for the rows and the files of these pages, and for the pass that a new category starts over every page."""
    for _ in range(300):
        if (not any(underived(root, path) for path in paths) and not (files and unprojected(root))
                and mode.status(root)["registry"] == rederive.CURRENT):
            return
        await asyncio.sleep(0.1)
    raise AssertionError("the derivation did not finish")


def test_the_engine_answers_the_owners_searches_exactly_as_python_does(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    # The page read's vault releases only what its migration needs; the scoreboard's fixture also adds records.
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    log = tmp_path / "log" / "queries.jsonl"

    async def scenario():
        async with serving() as client:
            reply = {}
            for tool, args in fixtures.FIXTURES["open"].steps:
                if args.get("operation") == "files.delete":  # this vault is nested and the scoreboard's is flat
                    args = {**args, "arguments": {**args["arguments"], "path": reply["path"]}}
                reply = await call(client, tool, args)
            for tool, args in PAGES:
                reply = (await client.call_tool(*public_call(tool, args), raise_on_error=False)).structured_content
                assert "path" in reply, reply
            folder = kbdir.managed_root(vault_root).relative_to(vault_root) / "Insights"
            saved = [(folder / name).as_posix() for name in SAVED]
            for path, text in zip(saved, SAVED.values(), strict=True):
                await asyncio.to_thread(save, vault_root, path, text)
            await settled(vault_root, saved)
            await asyncio.to_thread(find.await_query_resolver_build, vault_root, 60)

            asked = [(case.id, case.args) for case in cases.load(BENCHMARK / "public_cases.jsonl")
                     if case.op == "search" and case.fixture == "open"]
            asked += [(query, {"query": query}) for query in SEARCHES]
            graphed = plain = 0
            for shape, args in asked:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                if shape in REFUSED:
                    assert (served.status, served.reason, served.reply) == ("not_served", REFUSED[shape], None), shape
                    continue
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                rows = logged_searches(log)[before:]
                assert len(rows) == 1, (shape, rows)
                same_search(oracle, served, rows[0], shape)
                graphed += sum("graph" in hit for hit in oracle["hits"])
                plain += sum(hit["type"] is None or "status" in hit for hit in oracle["hits"])
            assert graphed and plain, "the searches reach a page by a link, and one without a type or with a status"

            # The release gate of a vault with collections looks for more hits than it shows, so each lane is read
            # deeper. Lanes no longer than that show it on these few pages.
            with monkeypatch.context() as short:
                short.setattr(ranking_config, "_ACTIVE_RANKING_LOADED", True)
                short.setattr(ranking_config, "_ACTIVE_RANKING", dataclasses.replace(
                    ranking_config.DEFAULT_RANKING, candidate_multiplier=1, candidate_floor=1))
                deeper = 0
                for query in SEARCHES:
                    args = {"query": query, "limit": 2}
                    served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                    before = len(logged_searches(log))
                    oracle = await python_search(client, args)
                    [row] = logged_searches(log)[before:]
                    same_search(oracle, served, row, f"{query}, over short lanes")
                    shallow = await asyncio.to_thread(engine_search, engine_client, vault_root, args, spare_hits=0)
                    deeper += (shallow.reply, shallow.intents) != (served.reply, served.intents)
                assert deeper, "no search shows how deep its lanes are read"

            query = {"query": "kelp"}
            changed = {
                "a vault that ranks by embeddings": ({"embeddings": True}, "vector_lane"),
                "another stemmer": ({"stemmer": "0"}, "registry_skew"),
                "a vocabulary the snapshot does not hold": (
                    {"overlays": [{"path": saved[0], "sha256": "0" * 64}]}, "registry_skew"),
                "rows of another schema": ({"derived": {
                    **read_engine_search_state.search_frame_state(vault_root)["derived"], "catalogue_schema": "0"}},
                    "derivation_behind"),
            }
            for shape, (search, reason) in changed.items():
                reply = await asyncio.to_thread(engine_search, engine_client, vault_root, query, **search)
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape

            # The worker keeps what the overlays say between requests. A status that a new overlay declares must count
            # at once: one read from the older bytes would rank the superseded page as a current one.
            overlay = (kbdir.managed_root(vault_root).relative_to(vault_root) / "_Schema/statuses.yaml").as_posix()
            await asyncio.to_thread(
                save, vault_root, overlay, "schema_version: 1\nentries:\n  ebbed:\n    attributes: {class: superseded}\n")
            ebbed = (folder / "Ebbed kelp plan.md").as_posix()
            await asyncio.to_thread(save, vault_root, ebbed, SAVED["Paused kelp plan.md"].replace("draft", "ebbed"))
            await settled(vault_root, [overlay, ebbed])
            served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "kelp plan waits"})
            before = len(logged_searches(log))
            oracle = await python_search(client, {"query": "kelp plan waits"})
            assert "ebbed" in {hit.get("status") for hit in oracle["hits"]}, oracle
            same_search(oracle, served, logged_searches(log)[before], "a new overlay")

            # Python names a hit by its file, so a page whose file is not written yet gets no id there.
            with monkeypatch.context() as parked:
                parked.setattr(projector.Projector, "run_pass", lambda _self: projector.PassReport())
                waiting = (folder / "Unwritten kelp page.md").as_posix()
                await asyncio.to_thread(save, vault_root, waiting, "# Unwritten kelp page\n\nKelp again.\n")
                await settled(vault_root, [waiting], files=False)
                reply = await asyncio.to_thread(engine_search, engine_client, vault_root, query)
                assert (reply.status, reply.reason) == ("not_served", "projection_behind")

            # A page saved a moment ago is in no index yet, so a search over the index would miss it.
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await client.call_tool(*public_call("create_note", {
                    "title": "Fresh kelp", "content": "Kelp today.\n\n## Observations\n- [finding] New kelp",
                    "type": "insight", "unlinked_reason": "standalone",
                }), raise_on_error=False)
                reply = await asyncio.to_thread(engine_search, engine_client, vault_root, query)
                assert (reply.status, reply.reason) == ("not_served", "derivation_behind")

    asyncio.run(scenario())


async def linked(root: Path) -> None:
    """Hold what a running service holds, the corpus for the citations and the names of the pages for the links that
    a hit shows, and wait for the index of the links."""
    await asyncio.to_thread(semantic_contract.build_corpus_context, root)
    assert await asyncio.to_thread(find.await_query_resolver_build, root, 60) is not None
    for _ in range(300):
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            if store.execute("SELECT 1 FROM item_reference_state WHERE target_id = '' AND ready = 1").fetchone():
                return
        await asyncio.sleep(0.1)
    raise AssertionError("the index of the links did not become ready")


def test_searches_over_files_links_and_collections_match_python(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    log = tmp_path / "log" / "queries.jsonl"

    async def scenario():
        async with serving() as client:
            for name, args in (*PAGES, *fixtures.RECORDS):
                await call(client, name, args)
            pages = kept_pages()
            for path, text in pages.items():
                await asyncio.to_thread(save, vault_root, path, text)
            card = await asyncio.to_thread(  # as the service files an upload
                server_transfer._preserve_under_guard, vault_root, preserve.preserve_stream,
                scope="harbor", category="exports", filename="supplier.json", max_bytes=1 << 20,
                stream=io.BytesIO(b'{"supplier": {"name": "Brightwater", "account": "EE81 7700 1234 5678 9012"}}'))
            await settled(vault_root, [*pages, card["sidecar_path"]])
            survey = await python_search(client, {"query": "breakwater survey", "limit": 1})
            sightings = "Knowledge Base/Records/Cargo/_collection.md"
            await call(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": sightings, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
            await call(client, "add_record", {"collection": sightings, "why": "An invented sighting.",
                                              "item": {"label": "crate", "page": survey["hits"][0]["ref"]}})
            await settled(vault_root, list(pages))
            monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # the citations read what it holds
            await linked(vault_root)
            await python_search(client, {"query": "supplier"})  # brings the index of dataset values up to date

            wrong = {}
            fields, linked_by = set(), {}
            for args, reason in KEPT_SEARCHES:
                shape = json.dumps(args)
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                [row] = logged_searches(log)[before:]
                fields |= {field for hit in oracle["hits"] for field in hit}
                linked_by |= {hit["title"]: hit["graph"].get("history") for hit in oracle["hits"] if "graph" in hit}
                try:
                    if reason is None:
                        same_search(oracle, served, row, shape)
                    else:
                        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), oracle
                except AssertionError as error:
                    wrong[shape] = str(error)[:1500]
            assert not wrong, "\n\n".join(f"{shape}: {error}" for shape, error in wrong.items())
            wanted = {"media_type", "label", "capture_date_source", "pictures", "pictures_truncated", "passage"}
            assert wanted <= fields, "the searches reach every field that a file or a link adds"
            sheds = {shed: linked_by.get(f"{shed} shed", "unlinked") for shed in SHEDS}
            assert (sheds["Grey"], sheds["Red"]) == (True, None), sheds

    asyncio.run(scenario())


def entity_page(at: int, title: str, kind: str = "person", **front) -> str:
    fields = {"type": "entity", "entity_type": kind, "title": title, "exomem_id": f"00000000-0000-4000-8000-{at:012d}",
              "updated": "2025-02-04", **front}
    return "".join(["---\n", *(f"{key}: {json.dumps(value)}\n" for key, value in fields.items() if value is not None),
                    f"---\n\n# {title}\n\nA page of the harbor register.\n"])


#: The hub pages of people and firms, and pages about them. One person has no id, one has left, one has the name of a
#: firm for an affiliation, and the pages in a folder of a folder and of another type are no entities.
ENTITIES = "Knowledge Base/Entities"
PEOPLE = {
    f"{ENTITIES}/People/Marta Vane.md": entity_page(
        201, "Marta Vane", aliases=["Marta", "M. Vane"], relationship="colleague", tags=["crane"]),
    f"{ENTITIES}/People/Ingrid Holm.md": entity_page(
        202, "Ingrid Holm", relationship="colleague and diver", affiliation="Brightwater", exomem_id=None),
    f"{ENTITIES}/People/Oskar Lind.md": entity_page(203, "Oskar Lind", status="archived", relationship="colleague"),
    f"{ENTITIES}/People/Jon\u00e1\u0161 Kr\u00e1l.md": entity_page(204, "Jon\u00e1\u0161 Kr\u00e1l", aliases="Jonas"),
    f"{ENTITIES}/People/Register.md": file_page(205, "Register", "Marta and Oskar."),
    f"{ENTITIES}/People/Old/Piet Moor.md": entity_page(206, "Piet Moor", relationship="colleague"),
    f"{ENTITIES}/Organizations/Brightwater.md": entity_page(
        207, "Brightwater", "organization", tags=["supplier"], aliases=["Bright Water Ltd"]),
    f"{FOLDER}/Crane report.md": file_page(208, "Crane report", "The tall rigger moved the crane. See [[Marta Vane]].", type="insight"),
    f"{FOLDER}/Dive log.md": file_page(
        209, "Dive log", "The crane went under.\n\n## Relations\n\n- supports: [[Ingrid Holm]]", type="insight"),
}
#: Searches that ask for someone or something, each with whether Python names anything in answer to it.
ASKED = (
    ("who is Marta Vane", True), ("the colleague marte who runs the crane", True), ("two colleagues at the crane", True),
    ("the rigging colleague of the crane", True), ("the diver among my colleagues", True), ("supplier Brightwater", True),
    ("three friends of the zeppelin", True), ("colleague Oskar Lind", True), ("which firm does Ingrid Holm know", True),
    ("Jon\u00e1\u0161 the harbor colleague", True), ("someone unheard of", False), ("whose crane report", True),
    ("the colleagues Marta Vane and Ingrid Holm", True),
)


@pytest.mark.parametrize("gated", (False, True))
def test_a_search_for_someone_names_the_entities_that_python_names(vault_root, engine, tmp_path, monkeypatch, gated):  # noqa: F811
    """The engine reads the hub pages, the query's words and the links of the hits by itself. Any of them read in
    another way names another person, or none. In a vault with a collection the release gate acts, and the block must
    not tell what was counted over every entity."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    log = tmp_path / "log" / "queries.jsonl"

    async def scenario():
        async with serving() as client:
            # The first write through the service makes the index of pending writes, which the engine asks.
            await client.call_tool(*public_call(*PAGES[0]))
            if gated:
                made = await client.call_tool("manage_memory", {"operation": "records.create", "arguments": {
                    "manifest_path": "Knowledge Base/Records/Cargo/_collection.md", "manifest_text": CARGO,
                    "why": "Invented sightings.", "scaffold": True}})
                assert "error" not in made.structured_content, made
            for path, text in PEOPLE.items():
                await asyncio.to_thread(save, vault_root, path, text)
            await settled(vault_root, list(PEOPLE))
            for _ in range(100):  # a running service reads the hub pages beside the first search
                if "referents" in await python_search(client, {"query": ASKED[0][0]}):
                    break
                await asyncio.sleep(0.1)
            wrong, held = {}, []
            for query, names in ASKED[:3] if gated else ASKED:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": query})
                before = len(logged_searches(log))
                oracle = await python_search(client, {"query": query})
                [row] = logged_searches(log)[before:]
                block = oracle.get("referents")
                held.append(block or {})
                try:
                    assert (block is not None) == names, oracle
                    same_search(oracle, served, row, query)
                except AssertionError as error:
                    wrong[query] = str(error)[:1500]
            assert not wrong, "\n\n".join(f"{query}: {error}" for query, error in wrong.items())
            shown = json.dumps(held)
            assert ("reasons" in shown) != gated, shown
            assert gated or {kind for kind in ("exact_name", "fuzzy_name", "graph") if kind not in shown} == set(), shown

    asyncio.run(scenario())


def test_the_engines_word_vectors_are_the_workers_own_words():
    """The engine's unit test compares its words with this file. A stale file would let the two cut words apart."""
    for line in VECTORS.read_text(encoding="utf-8").splitlines():
        text, indexed, asked = line.split("\t")
        assert " ".join(bm25.tokenize(text)) == indexed, text
        assert " ".join(bm25.tokenize(text, query=True)) == asked, text
