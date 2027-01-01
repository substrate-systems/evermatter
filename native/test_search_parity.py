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
import itertools
import json
import os
import random
import re
import sqlite3
import statistics
import subprocess
import sys
import time
import unicodedata
from collections import Counter
from contextlib import asynccontextmanager, closing
from difflib import unified_diff
from pathlib import Path

import pytest
from _public_call import public_call
from fastmcp import Client
from httpx import ASGITransport, AsyncClient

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
    commands,
    deferred_index,
    extraction_parts,
    face_store,
    find,
    kbdir,
    media_readings,
    note_types,
    ocr_facts,
    preserve,
    ranking_config,
    read_door_release,
    read_door_search,
    read_door_serve,
    read_engine_client,
    read_engine_search_state,
    scene_frames,
    semantic_contract,
    server_transfer,
    vault,
)
from evermatter import server as server_module  # noqa: E402
from evermatter.collection_store import capability, connection  # noqa: E402
from evermatter.governance import egress, lifecycle, policy  # noqa: E402
from evermatter.vault_store import derivation, mode, projector, rederive  # noqa: E402

pytestmark = pytest.mark.timeout(400)

BENCHMARK = REPOSITORY / "benchmarks" / "read_conformance"
VECTORS = REPOSITORY / "native" / "read-engine" / "src" / "search" / "word_vectors.txt"

#: The scoreboard's searches that Python answers for now, each with the engine's reason.
REFUSED = {
    "search-deep": "args_unported",
    "search-unknown-option": "args_unported",
}

#: Pages that the fixture has no like of: one that only a link reaches, one with a status, one without a type.
PAGES = (
    ("create_note", {"title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
                     "content": "The stones were measured twice.\n\n## Observations\n- [finding] The wall holds #stone"}),
    ("create_note", {"title": "Kelp census", "type": "insight",
                     "content": "Kelp was counted. See [[Breakwater survey]].\n\n## Observations\n- [finding] Kelp grew #kelp"}),
)
SAVED = {
    "Paused kelp plan.md": "---\ntype: insight\ntitle: Paused kelp plan\nstatus: draft\nupdated: 2025-02-03\n---\n\n"
                           "# Paused kelp plan\n\nThe kelp plan waits.\n",
    # Only a transcript of an import reads otherwise than any other page.
    "Imported kelp page.md": "---\ntype: insight\ntitle: Imported kelp page\nimported_from: old/kelp.md\n"
                             "updated: 2025-02-04\n---\n\n# Imported kelp page\n\nThe harbor kept its kelp.\n",
    "Loose kelp page.md": "# Loose kelp page\n\nA page that states no type. Kelp again, counted.\n",
    # The older of these pages, the better its words match: a literal lane as short as the others lacks the best one.
    **{f"Brine crate {at}.md": f"---\ntype: insight\ntitle: Crate {at}\nupdated: 2025-03-0{at + 1}\n---\n\n"
                               f"# Crate {at}\n\nBrine.{' Salted boards.' * at * 9}\n" for at in range(7)},
}
#: A skill page states no type, and a hit shows the type of a skill for it. A page of that name is none where text is
#: only captured, or without a description.
SKILLS = {
    "Insights/tide-tables/SKILL.md": "---\nname: tide-tables\ndescription: Read a tide table.\n---\n\n# Reading\n\n"
                                     "Open the almanac.\n",
    "Insights/tide-drafts/SKILL.md": "---\nname: tide-drafts\n---\n\n# Draft\n\nClose the almanac.\n",
    "Sources/Articles/tide-kit/SKILL.md": "---\nname: tide-kit\ndescription: Someone else's kit.\n---\n\n# Kit\n\n"
                                          "Buy the almanac.\n",
}
#: Searches beyond the scoreboard's: by a link, by a date word, by a relation word, by a phrase, by many words. The
#: phrase and the relation word give the lanes other weights, and `counted grew` puts a page that only a link reaches
#: beside one that only its words reach, so a weight on the wrong lane changes their order.
SEARCHES = (
    '"kelp" counted grew', "links kelp counted grew",
    "kelp census", "kelp", "latest kelp census", "links to the kelp census", '"kelp plan"', "KELPS counted twice",
    "the kelp plan waits for the harbor tide to turn at noon", "stones", "what is a the of", "kelp-plan", "k", "brine",
    "almanac",
)
#: A filter makes every lane as deep as the pages that pass it, so the newest crate also gets the vote of its words.
FILTERED = {"query": "brine", "types": ["insight"]}
#: Searches without words list the newest pages, the ones without a day last.
LISTED = (
    {"query": "", "limit": 100}, {"query": "", "limit": 100, "detail": "full"}, {"query": " \t", "limit": 1},
    {"query": "", "types": ["insight"], "limit": 3}, {"query": "", "tags": ["KELP"]}, {"types": ["no such type"]},
    {"query": "", "options": {"exclude_file_types": ["note"]}}, {"query": "", "projects": ["alpha"], "limit": 50},
    {"query": None, "types": ["insight"], "limit": 100, "options": {"rerank": False}},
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


def proven(root: Path, reply: read_engine_client.EngineReply, *, search: bool = False,
           due_rows: list[dict] | tuple = ()) -> read_engine_client.EngineReply:
    """The engine's reply, once the door's own proof accepts it. Catches a reply that the door would hand back every time:
    nothing would compare it with Python's then, and no comparison would say so."""
    if reply.served and "error" not in reply.reply:  # the door hands a refusal back before it looks for a page in it
        faults = read_door_release.read(root, reply, due_rows=due_rows).check(
            root, reply.reply, read_door_search.logged_paths(reply) if search else None, search=search)
        assert not faults, (faults, reply.records, reply.reply)
    return reply


def engine_search(engine_client, root: Path, args: dict, *, rest: bool = False, **search) -> read_engine_client.EngineReply:
    """Ask the engine as the door will. ``search`` replaces members of the frame's ``state.search``."""
    frame = owner_frame(root)
    if rest:
        frame["state"]["read"] = read_engine_client.read_frame_state(root, surface_kind="rest")
    state = frame["state"]["search"] = {**read_engine_search_state.search_frame_state(root), **search}
    # The derived files that the state names are granted with the store's own.
    folder = Path(frame["store"]["root"])
    related = []
    if args.get("people"):
        try:
            frame["state"]["people"], related = read_door_search.face_frame(root, args["people"])
        except read_door_search.Pass:
            pass  # The direct engine must also refuse a frame without an admitted restriction.
    vectors, images = (state[name] or {} for name in ("vectors", "images"))
    for name in (vectors and vectors["sidecar"]["file"], images.get("file"), state["values"]["file"], *related):
        if name and (folder / name).exists():
            frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
    return proven(root, engine_client.request("search", args, **frame), search=True)


def logged_searches(log: Path) -> list[dict]:
    """What the worker recorded of each search, without the writer's own stamps."""
    stamps = {"ts", "ts_utc", "outcome", "error_code", "duration_ms", "request_id", "session_id", "timings"}
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
    return [{key: value for key, value in row.items() if key not in stamps} for row in rows]


def lenders(path: str, hit: dict, query: str) -> set[str]:
    """The units beside its own page, at `path`, that a hit shows something of: the collection of a row that cites it, the page
    that replaces it, the picture of its video, and the part that holds the words that matched."""
    paths = {SIGHTINGS for _ in hit.get("cited_by", ())}
    names = [link.strip("[]").split("|")[0].rpartition("/")[2] for link in hit.get("superseded_by", ())]
    paths |= {f"{FOLDER}/{name}.md" for name in names if name != LOST}
    if "scene_frame" in hit:
        paths.add(f"{hit['scene_frame']}.md")
    if hit.get("matched_part", 1) > 1:
        paths.add(extraction_parts.part_path(Path(path), hit["matched_part"]).as_posix())
    if not query.strip():
        paths |= {newer for newer, source in NEWER.items() if source == path}
    return paths


def heading(path: str) -> str:
    """The title that a page of the vault gives itself in its first heading."""
    lines = (vault.resolve_vault() / path).read_text(encoding="utf-8").splitlines()
    return next((line.removeprefix("# ") for line in lines if line.startswith("# ")), "")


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
    ours = [(record["path"], json.loads(record["fragment"] or "null")) for record in served.records]
    beside = {path for path, unit in ours if (path, unit) not in released}
    # A link that shows its page's title names that page too, and so does one that is shown as it was written.
    links = {name for hit in oracle["hits"] for name in re.findall(r"\[\[([^]|#]+)", hit.get("excerpt", ""))}
    beside -= {path for path, unit in ours if unit is None
               and {heading(path), Path(path).stem, path.removesuffix(".md"),
                    path.removesuffix(".md").removeprefix("Knowledge Base/")} & links}
    beside -= {f"{path}.md" for path, hit in zip(shown, oracle["hits"], strict=True) if "id" not in hit}
    assert [unit for unit in ours if unit in released] == released, shape
    assert beside == {lender for path, hit in zip(shown, oracle["hits"], strict=True) for lender in lenders(path, hit, logged["query"])}, shape
    # A dataset's values leave at the full level or not at all, so the door must know them.
    values = [hit for hit in oracle["hits"] if "id" not in hit]
    assert [json.loads(record["fragment"]) for record in served.records if record.get("whole")] == values, shape
    # Later ranking reads this row, so a wrong one changes what the owner finds next.
    [intent] = served.intents
    expected = {"kind": "query_log", **logged}
    wrong = [key for key in intent | expected if intent.get(key) != expected.get(key)]
    ours, theirs = (json.dumps({key: row.get(key) for key in wrong}, indent=1).splitlines() for row in (intent, expected))
    assert not wrong, "\n".join([shape, *unified_diff(theirs, ours, "python", "engine", n=9, lineterm="")])


def same_error(oracle: dict, served: read_engine_client.EngineReply, rows: list[dict], shape: str) -> None:
    """Python's refusal of a search, which the engine gives in the same bytes. Python logs no search that it refuses."""
    assert list(oracle) == ["error"] and rows == [], (shape, oracle, rows)
    assert (served.status, served.reason, served.records, served.intents) == ("served", None, [], []), (shape, oracle)
    assert json.dumps(served.reply) == json.dumps(oracle), shape


async def same_deep_search(client, engine_client, root: Path, log: Path, args: dict) -> dict:
    """Python's reply with the pack that `deep` adds. The engine refuses `deep`, so the door asks it for the hits alone
    and the worker adds their pack: a pack of other pages, or in another place of the reply, answers another way."""
    served = await asyncio.to_thread(engine_search, engine_client, root, args)
    assert served.served, (args, served)
    paths = [hit["path"] for hit in served.intents[0]["top_k"]]
    reply = await asyncio.to_thread(commands.deep_engine_reply, root, served.reply, paths)
    before = len(logged_searches(log))
    oracle = await python_search(client, {**args, "deep": True})
    [row] = logged_searches(log)[before:]
    same_search(oracle, dataclasses.replace(served, reply=reply), row, f"{args}, deep")
    return oracle


#: Where the pages of files are kept in this vault, and an id for each.
KEPT = "Knowledge Base/Evidence/harbor"
FOLDER = "Knowledge Base/Notes/Insights"
TALKS = "Knowledge Base/Sources/Talks"
SIGHTINGS = "Knowledge Base/Records/Cargo/_collection.md"
LOST = "Lost quay rule"
#: Pages that are newer than the page of the file that they belong to. Without words that one shows the text of the newest.
NEWER = {f"{KEPT}/papers/.long-log.pdf.parts/part-03.md": f"{KEPT}/papers/long-log.pdf.md",
         f"{KEPT}/video/crossing.mp4.frame-1.png.md": f"{KEPT}/video/crossing.mp4.md"}


def file_page(at: int, title: str, body: str, **front) -> str:
    """A page that stands for a file, as an upload writes it."""
    fields = {"type": "source", "exomem_id": f"00000000-0000-4000-8000-{at:012d}", "title": title,
              "updated": "2025-02-04", **front}
    return "".join(["---\n", *(f"{key}: {json.dumps(value)}\n" for key, value in fields.items()), "---\n\n",
                    f"# {title}\n\n{body}\n"])


def with_readings(page: str, text: str, *units: media_readings.Unit) -> str:
    """The page of a picture whose first word the server read in its upper left corner, and what a person made of it."""
    pixels, digest = (100, 100), media_readings._digest(text)
    batches = [media_readings.Batch("0" * 64, 9, "invented", media_readings.SERVER, None, pixels=pixels,
                                    words=((88, 10, 10, 20, 10, 0, len(text.split()[0])),), text_sha256=digest)]
    if units:
        batches.insert(0, media_readings.Batch("0" * 64, 9, "a reader", media_readings.PERSON, None, units=units))
    page = media_readings.with_block(page, batches)
    assert media_readings.read(page, {"reading_units": len(units) + 1}).damaged is None
    return page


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


#: The pictures of a video's scenes, each with the words in it.
SCENES = {"scene-001-t1000ms.jpg": "Signal flags.", "scene-002-t48000ms.jpg": "Spray.", "scene-003-t52500ms.JPG": "Hull."}


def kept_pages() -> dict[str, str]:
    """Pictures and their labels, documents and their passages, a video's frame, and the parts of a long text."""
    picture = {"media_type": "image", "ocr_confidence": 41.5}
    long = " ".join(f"caf\u00e9 line {at} of the wall report." if at != 260 else "Mortar crumbles." for at in range(420))
    log = f"{KEPT}/papers/long-log.pdf"
    table = "Kelp moves at low water.\nPier caf\u00e9."
    pages = {
        f"{KEPT}/scans/tide-table.png.md": with_readings(file_page(
            1, "Tide table", extracted(table, "ke1p rnoves garbled"),
            evidence_file=f"{KEPT}/scans/tide-table.png", capture_date="2024-07-14", capture_date_source="exif",
            capture_time="2024-07-14T18:02:59+03:00", **picture), table),
        # A person read the first word in another way, and a search reads that.
        f"{KEPT}/scans/slipway.png.md": with_readings(file_page(
            210, "Slipway", extracted("Raiis of the slipway."), evidence_file=f"{KEPT}/scans/slipway.png",
            binary_sha256="0" * 64, updated="2025-02-01", **picture), "Raiis of the slipway.",
            media_readings.Unit("c1", (0.0, 0.0, 0.5, 0.5), "Rails", None)),
        f"{KEPT}/scans/pier.png.md": file_page(
            2, "Pier", extracted("Planks of the pier."), evidence_file=f"{KEPT}/scans/pier.png",
            capture_time="2023-01-02 06:05", **picture),
        f"{KEPT}/buoy.png.md": file_page(
            3, "Buoy", "A picture without text.", evidence_file=f"{KEPT}/buoy.png", capture_date="2022-12-31",
            capture_time="2023-01-01T00:10:00Z", **picture),
        f"{KEPT}/mole.png.md": file_page(4, "Mole", "Worn stones.", evidence_file=f"{KEPT}/mole.png", **picture),
        # A picture and a document that were not read to their end, as the label of each says, and a note with the picture.
        f"{KEPT}/scans/sluice.png.md": file_page(
            220, "Sluice", extracted(ocr_facts.with_incomplete_notice("Millrace paddles.", ocr_facts.LIMIT)),
            evidence_file=f"{KEPT}/scans/sluice.png", extracted_by=ocr_facts.incomplete_engine("tesseract"),
            updated="2025-02-01", **picture),
        f"{KEPT}/papers/weir.pdf.md": file_page(
            221, "Weir", extracted("Eel ladders."), media_type="document", evidence_file=f"{KEPT}/papers/weir.pdf",
            extracted_by=ocr_facts.incomplete_engine("pdfium"), updated="2025-02-01"),
        f"{FOLDER}/Penstock.md": "# Penstock\n\nThe penstock turns slowly: [[sluice.png]].\n",
        f"{KEPT}/papers/wall-report.pdf.md": file_page(
            5, "Wall report", extracted(long), media_type="document", evidence_file=f"{KEPT}/papers/wall-report.pdf"),
        f"{KEPT}/papers/earlier-reading.md": file_page(
            6, "Earlier reading", extracted("The earlier reading of the gauge.", "gau9e garbled"), ocr_confidence=30),
        f"{KEPT}/video/crossing.mp4.md": file_page(
            7, "Crossing", "The ferry crosses.", media_type="video", evidence_file=f"{KEPT}/video/crossing.mp4"),
        f"{KEPT}/video/crossing.mp4.frame-1.png.md": file_page(
            8, "Crossing at one second", extracted("Ferry and gulls."), parent_media=f"{KEPT}/video/crossing.mp4",
            evidence_file=f"{KEPT}/video/crossing.mp4.frame-1.png", frame_ts=1.0, updated="2025-02-07", **picture),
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
    # Recordings, whose lines a hit names by their time, and the pictures that one of them keeps of its scenes.
    spoken = "[00:05] The pilot boards early.\n[01:40] The dredger\nblocks the channel.\n[1:02:10] Thanks.\n"
    regatta = f"{KEPT}/video/regatta.mp4"
    pages |= {
        f"{KEPT}/talks/briefing.m4a.md": file_page(
            10, "Briefing", extracted(spoken), media_type="audio", evidence_file=f"{KEPT}/talks/briefing.m4a"),
        f"{KEPT}/talks/unread.m4a.md": file_page(
            11, "Unread tape", "[00:07] Gulls.\n[02:30] The bosun whistles twice.\n[02:40] Gulls.", media_type="audio",
            evidence_file=f"{KEPT}/talks/unread.m4a"),
        f"{KEPT}/papers/minutes.txt.md": file_page(
            12, "Minutes", extracted(spoken.replace("dredger", "surveyor")), media_type="text",
            evidence_file=f"{KEPT}/papers/minutes.txt"),
        f"{regatta}.md": file_page(
            13, "Regatta", extracted("[00:02] Boats gather.\n[00:50] The yawl capsizes.\n[01:30] Applause."),
            media_type="video", evidence_file=regatta),
    }
    for scene, (name, words) in enumerate(SCENES.items(), 1):
        pages[f"{regatta}.frames/{name}.md"] = file_page(
            13 + scene, f"Regatta scene {scene}", extracted(words), parent_media=regatta,
            evidence_file=f"{regatta}.frames/{name}", frame_ts=scene_frames.parse_frame_ts(name),
            **picture)
    # A captured conversation, which leads the note that cites it where its own turns answer, and one that is quoted as
    # it was sent.
    call = "[00:00] Mira: The foreman wants a second hoist.\n[00:20] Tam: The hoist costs too much.\n[00:40] Mira: Agreed."
    pages |= {
        f"{TALKS}/Hoist call.md": file_page(20, "Hoist call", extracted(call)),
        f"{TALKS}/Sent call.md": file_page(21, "Sent call", "```text\n[00:00] Mira: The gantry costs too much.\n[00:20] Tam: Agreed.\n```"),
        f"{FOLDER}/Hoist decision.md": "---\ntype: insight\ntitle: Foreman hoist\nupdated: 2025-02-08\nsources:\n"
                                       '  - "[[Sources/Talks/Hoist call]]"\n---\n\n# Foreman hoist\n\n'
                                       "The foreman hoist waits. The hoist costs. The foreman wants a second hoist.\n",
    }
    pages[f"{FOLDER}/Winch notes.md"] = WINCH
    # One paragraph for each kind of cut: in a wikilink, a bare address (which is text), code, a link's target, and a link that never closes.
    pages[f"{FOLDER}/Kiln checklist.md"] = "\n\n".join((
        "# Kiln checklist",
        "Glazework " + "check the clay. " * 5 + "Check [[Harbor album|the pictures]] before firing.",
        "Slipwork " + "check the clay. " * 5 + "Write to mailto:workshop@example.com before firing.",
        "Kilnwork " + "check the clay. " * 5 + "Read `kiln[gas](high)` before firing.",
        "[the old\ngauge table](Notes/Gauge_(old).md) " + "check the clay. " * 5 + "Then the claywork dries.",
        "Velnari shows `[[Harbor album]]` and [[Harbor album|Sovren]] before firing.",
        "Brickwork " + "check the clay. " * 5 + "Check [[Harbor album before firing.",
    )) + "\n"
    # The file name of the first page leads to it, but two pages have the title, so a reader sees the link as it is stored.
    pages |= {f"{FOLDER}/{name}.md": "---\ntype: insight\ntitle: Groyne\n---\n\n# Groyne\n\nPlain.\n"
              for name in ("groyne", "second-groyne")}
    pages[f"{FOLDER}/Sand watch.md"] = "# Sand watch\n\nSandwork starts at [[groyne]] before firing.\n"
    # A list without words shows the start of a page, so its cut falls in a link here whatever stands before it.
    pages[f"{FOLDER}/Rows of links.md"] = "# Rows of links\n\n" + "[[Harbor album|Pictures]] " * 20 + "\n"
    # A cut link beside words of a script that the engine does not read: no lane of the engine weighs such a trim.
    pages[f"{FOLDER}/Tile checklist.md"] = (
        "# Tile checklist\n\nTilework " + "check the clay. " * 5
        + "\u0421\u043c\u043e\u0442\u0440\u0438 [the old ledger](Notes/Ledger.md) before firing.\n"
    )
    # Pages that another page replaces, one of them by a page that is gone.
    for name, front in (("Quay rule", ""), ("Quay rule of 2023", 'status: superseded\nsuperseded_by: "[[Quay rule]]"\n'),
                        ("Quay rule of 2022", f'superseded_by: ["[[{FOLDER}/Quay rule of 2023|later]]", "[[{LOST}]]"]\n')):
        pages[f"{FOLDER}/{name}.md"] = f"---\ntype: insight\ntitle: {name}\n{front}---\n\n# {name}\n\nMoor at the quay.\n"
    # Another editor's line ends, among them one in the words that the excerpt shows.
    pages[f"{FOLDER}/Rope list.md"] = (
        "---\r\ntype: insight\r\ntitle: Rope list\r\n---\r\n\r\n# Rope list\r\n\r\n- A hawser\r\n- A bowline\rand a hitch\r\n")
    for shed in SHEDS:
        pages[f"{FOLDER}/{shed} shed.md"] = f"---\ntype: insight\ntitle: {shed} shed\n---\n\n# {shed} shed\n\nBoards.\n"
    for number, text in ((2, "The lighthouse keeper slept."), (3, "Leftover driftwood.")):
        pages[f"{KEPT}/papers/.long-log.pdf.parts/part-{number:02d}.md"] = extraction_parts.render_part(
            artifact_name="long-log.pdf", source_name="long-log.pdf.md", inherited={"type": "source"}, number=number,
            total=2, text=text, next_link=None, exomem_id=f"00000000-0000-4000-8000-{100 + number:012d}",
            date_iso="2025-02-07")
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

#: Small datasets, each with values that a search finds: an account, voyages whose records are nested, long and alike,
#: a list whose last records are past what the index reads, and a table that is no JSON.
DATASETS = {
    "supplier.json": {"supplier": {"name": "Brightwater", "account": "EE81 7700 1234 5678 9012"}},
    "supplier-2024.json": [{"name": "Brightwater", "accounts": ["EE81 7700 1234 5678 9012", None, 7, 0.1, 1e3, True]}],
    "voyages.json": {"season": "spring", "results": [
        {"vessel": "Brigantine Merrow", "master": {"name": "Quill", "years": 12}, "cargo": ["ballast", "slate\n  tiles"]},
        {"vessel": "Cutter Plover", "log": [f"Day {day}: " + "calm sea " * 35 for day in range(4)], "berth": "Fathom quay"},
        {"vessel": "Cutter Dunlin", "berth": "north"},
        {"vessel": "Cutter Curlew", "berth": "south"},
        {"vessel": "Oiled winch", "berth": "east"},
    ]},
    "manifest.json": [{"held_in_the_northern_warehouse_" * 3: {"goods": f"Tallow {at}", "tonnes": at}} for at in range(400)],
    "levels.csv": "station,level\nHeron gauge,4.2\n",
    "kiln.json": {"item": "stoneware " + "x" * 190 + " [workshop guide](Notes/Workshop Handbook.md)"},
}


async def filed(root: Path, name: str, held) -> str:
    """Keep a dataset as the service files an upload, and return the page that describes it."""
    text = held if isinstance(held, str) else json.dumps(held)
    card = await asyncio.to_thread(
        server_transfer._preserve_under_guard, root, preserve.preserve_stream, scope="harbor", category="exports",
        filename=name, max_bytes=1 << 20, stream=io.BytesIO(text.encode()))
    return card["sidecar_path"]


#: What a hit says of the moment, the picture or the part that matched.
MOMENTS = ("transcript_match_at", "scene_frame", "scene_match_at", "matched_part")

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
    ({"query": "glazework"}, None),
    ({"query": "claywork"}, None),
    ({"query": "slipwork"}, None),
    ({"query": "kilnwork"}, None),
    ({"query": "velnari"}, None),
    ({"query": "sandwork"}, None),
    # Most words of this query are in no page, and the whole title of one page stands in it.
    ({"query": "who painted that ferry times board during last winter"}, None),
    ({"query": "brickwork"}, None),
    ({"query": "stoneware"}, None),
    ({"query": "mortar crumbling"}, None),
    ({"query": "caf\u00e9 260"}, None),
    ({"query": "earlier gauge"}, None),
    ({"query": "ferry", "limit": 1}, None),
    ({"query": "ferry"}, None),
    ({"query": "leftover driftwood"}, None),
    ({"query": "moor quay"}, None),
    # The second part of a document matches, and its Source is the hit.
    ({"query": "lighthouse keeper"}, None),
    ({"query": "keeper slept"}, None),
    # A frame matches, and its video, which holds no word of the query, is the hit.
    ({"query": "harbor deliveries"}, None),
    ({"query": "signal flags"}, None),
    # A line of a recording matches, and its video shows the nearest of its scenes.
    ({"query": "dredger blocks channel"}, None),
    ({"query": "bosun whistles"}, None),
    ({"query": "surveyor channel"}, None),
    ({"query": "yawl capsizes"}, None),
    ({"query": "foreman wants a second hoist"}, None),
    ({"query": "foreman wants a second hoist", "limit": 1}, None),
    ({"query": "gantry costs"}, "page_unported"),
    ({"query": "rails slipway"}, "page_unported"),
    ({"query": "millrace paddles"}, "page_unported"),
    ({"query": "eel ladders"}, "page_unported"),
    ({"query": "penstock turns"}, "page_unported"),
    ({"query": "tilework"}, "page_unported"),
    # A page leads the dataset that ranks with it, and takes the only place.
    ({"query": "winch oiled spring"}, None),
    ({"query": "winch oiled spring", "limit": 1}, None),
    ({"query": "barge drifting"}, None),
    ({"query": "boards red shed"}, None),
    ({"query": "cargo crates"}, None),
    # More rows cite the page than a hit names.
    ({"query": "breakwater survey"}, None),
    # Two datasets hold the account.
    ({"query": "EE81 7700 1234"}, None),
    ({"query": "EE81 7700 1234", "limit": 1}, None),
    ({"query": "EE81 7700 1234", "limit": 0}, None),
    ({"query": "EE81 7700 1234", "limit": -1}, None),
    ({"query": "ee8177001234"}, None),
    ({"query": "EE81 7700 1235"}, None),
    ({"query": "merrow ballast"}, None),
    ({"query": "master quill"}, None),
    ({"query": "plover fathom"}, None),
    ({"query": "cutter"}, None),
    # The page of a data file is a hit by its own words, beside the values in the file.
    ({"query": "voyages"}, None),
    ({"query": "supplier account"}, None),
    # A note outside the managed folder is a hit only for a search over the whole vault, and Python reads its file.
    ({"query": "barnacles scraped"}, None),
    ({"query": "barnacles scraped", "options": {"scope": "vault"}}, "page_unported"),
    ({"query": "tide table", "options": {"scope": "vault"}}, None),
    ({"query": "tide", "options": {"scope": "vault"}, "types": ["source"]}, None),
    ({"query": "tallow 17"}, None),
    ({"query": "heron gauge"}, "dataset_values"),
    # Without words: a video and a document show the text of their newest page, and a video the picture of its last scene.
    ({"query": "", "limit": 25}, None),
    ({"query": "", "limit": 2}, None),
    ({"query": "", "file_types": ["video"]}, None),
    ({"query": "", "file_types": ["document"], "limit": 2}, None),
    ({"query": "", "file_types": ["image"], "limit": 4}, None),
    # The older ones are the files that were not read to their end, and one that a person read in another way.
    ({"query": "", "limit": 100}, "page_unported"),
    ({"query": "", "file_types": ["document"]}, "page_unported"),
    ({"query": "", "file_types": ["image"]}, "page_unported"),
    ({"query": "", "options": {"scope": "vault"}, "types": ["insight"], "limit": 100}, None),
    # Python looks for the values of a dataset only when nothing filters the pages.
    ({"query": "EE81 7700 1234", "types": ["source"]}, None),
    ({"query": "ferry", "types": [" Insight "]}, None),
    ({"query": "kelp", "types": ["no such type"]}, None),
    ({"query": "tide table", "types": [], "filters": {}}, None),
    ({"query": "crane kelp", "tags": ["KELP"]}, None),
    ({"query": "kelp", "tags": [" kelp"]}, None),
    ({"query": "pier planks", "file_types": ["image"]}, None),
    ({"query": "wall report", "options": {"file_types": ["Document"]}}, None),
    ({"query": "tide table", "options": {"exclude_file_types": ["image"]}}, None),
    # A part passes with its document, and ranks for it.
    ({"query": "leftover driftwood", "file_types": ["document"]}, None),
    ({"query": "leftover driftwood", "types": ["insight"]}, None),
    ({"query": "breakwater survey", "types": ["source"]}, None),
)


def unprojected(root: Path) -> bool:
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        return store.execute("SELECT 1 FROM store_projection_queue").fetchone() is not None


async def link_names(root: Path) -> bool:
    """Have the names that Python resolves links by. Each commit drops them and a search does not build them: without them
    it reads a short link as a path and shows no titles, and it keeps that answer for the next search."""
    return await asyncio.to_thread(find.await_query_resolver_build, root, 60) is not None


async def settled(root: Path, paths, files: bool = True) -> None:
    """Wait for the rows and the files of these pages, for the pass that a new category starts over every page, and for
    the names of the links."""
    for _ in range(1200):
        if (not any(underived(root, path) or files and not (root / path).is_file() for path in paths)
                and not (files and unprojected(root))
                and mode.status(root)["registry"] == rederive.CURRENT and await link_names(root)):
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
            for tool, args in fixtures.steps("open", fixtures.NESTED):
                await call(client, tool, args)
            for tool, args in PAGES:
                reply = (await client.call_tool(*public_call(tool, args), raise_on_error=False)).structured_content
                assert "path" in reply, reply
            managed = kbdir.managed_root(vault_root).relative_to(vault_root)
            folder = managed / "Insights"
            saved = [*((folder / name).as_posix() for name in SAVED), *((managed / name).as_posix() for name in SKILLS)]
            for path, text in zip(saved, (*SAVED.values(), *SKILLS.values()), strict=True):
                await asyncio.to_thread(save, vault_root, path, text)
            await settled(vault_root, saved)
            await asyncio.to_thread(find.await_query_resolver_build, vault_root, 60)

            asked = [(case.id, case.args) for case in cases.load(BENCHMARK / "public_cases.jsonl")
                     if case.op == "search" and case.fixture == "open"]
            asked += [(query, {"query": query}) for query in SEARCHES] + [(json.dumps(args), args) for args in LISTED]
            [skill] = [kind.key for kind in note_types.shipped(note_types.agent_skill)]
            asked.append(("skills alone", {"query": "almanac", "types": [skill]}))
            graphed = plain = refusals = 0
            kinds = []
            for shape, args in asked:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                if shape in REFUSED:
                    assert (served.status, served.reason, served.reply) == ("not_served", REFUSED[shape], None), shape
                    continue
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                rows = logged_searches(log)[before:]
                if "error" in oracle:
                    # This vault has a page in the trash, so Python looks through each error before it leaves.
                    same_error(oracle, served, rows, shape)
                    refusals += 1
                    continue
                assert len(rows) == 1, (shape, rows)
                same_search(oracle, served, rows[0], shape)
                graphed += sum("graph" in hit for hit in oracle["hits"])
                plain += sum(hit["type"] is None or "status" in hit for hit in oracle["hits"])
                kinds += [sorted(str(hit["type"]) for hit in oracle["hits"])] if args.get("query") == "almanac" else []
            assert graphed and plain, "the searches reach a page by a link, and one without a type or with a status"
            assert refusals == 2, "Python refuses a value that it never gave and a filter that it does not know"
            assert kinds == [["None", "None", skill], [skill]], "one of three pages with the name of a skill is one"

            deep = [await same_deep_search(client, engine_client, vault_root, log, args) for args in (
                {"query": "kelp", "limit": 90}, {"query": "links kelp counted grew", "detail": "full"}, FILTERED,
                {"query": "", "limit": 90},
                {"query": "zzyzx"})]
            # Python pages no deep search, so the door hands a full page of the plain one back.
            for deeper in ({"query": "", "limit": 3}, {"query": "kelp", "limit": 1}):
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, deeper)
                assert served.reply["next_action"]["state"] == "more_results", served
                with pytest.raises(read_door_serve.Pass) as passed:
                    read_door_search.packed(vault_root, served, [], {**deeper, "deep": True},
                                            read_door_search.commits(vault_root))
                assert passed.value.reason == "deep_paging"
            oracle = await python_search(client, {**deeper, "deep": True})
            assert len(oracle["hits"]) == 1 and "pack" in oracle and "more_may_match" not in oracle, oracle
            for part in ("claims", "semantic_units", "neighborhood"):
                assert any(found["pack"][part] for found in deep), part
            assert deep[-1]["hits"] == [] and "next_action" in deep[-1], "a search that finds nothing has a pack too"

            # The release gate of a vault with collections looks for more hits than it shows, so each lane is read
            # deeper. Lanes no longer than that show it on these few pages.
            with monkeypatch.context() as short:
                short.setattr(ranking_config, "_ACTIVE_RANKING_LOADED", True)
                short.setattr(ranking_config, "_ACTIVE_RANKING", dataclasses.replace(
                    ranking_config.DEFAULT_RANKING, candidate_multiplier=1, candidate_floor=1))
                deeper, literal = 0, 0
                for args in (*({"query": query} for query in SEARCHES), FILTERED):
                    args = {**args, "limit": 2}
                    served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                    before = len(logged_searches(log))
                    oracle = await python_search(client, args)
                    [row] = logged_searches(log)[before:]
                    same_search(oracle, served, row, f"{args}, over short lanes")
                    shallow = await asyncio.to_thread(engine_search, engine_client, vault_root, args, release_gate=None)
                    assert shallow.status == "served", (args, shallow)
                    deeper += (shallow.reply, shallow.intents) != (served.reply, served.intents)
                    literal = max(literal, *(hit["signals"].get("keyword_rank", 0) for hit in row["top_k"]), 0)
                assert deeper, "no search shows how deep its lanes are read"
                assert literal > 4, "no search shows that the literal lane is read deeper than the others"

            query = {"query": "kelp"}
            changed = {
                "a vault that ranks by embeddings": ({"embeddings": True}, "vector_lane"),
                "another stemmer": ({"stemmer": "0"}, "registry_skew"),
                "a vocabulary the snapshot does not hold": (
                    {"overlays": [{"path": saved[0], "sha256": "0" * 64}]}, "registry_skew"),
                "rows of another schema": ({"derived": {
                    **read_engine_search_state.search_frame_state(vault_root)["derived"], "catalogue_schema": "0"}},
                    "rows_outdated"),
            }
            for shape, (search, reason) in changed.items():
                reply = await asyncio.to_thread(engine_search, engine_client, vault_root, query, **search)
                assert (reply.status, reply.reason, reply.reply) == ("not_served", reason, None), shape

            # The worker keeps what the overlays say between requests. A status that a new overlay declares must count
            # at once: one read from the older bytes would rank the superseded page as a current one.
            overlay = (managed / "_Schema/statuses.yaml").as_posix()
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

            # Python names a hit by its file. While a write waits, that is the version before it or an edit by hand, and a
            # page whose file is not written yet gets no id there.
            with monkeypatch.context() as parked:
                parked.setattr(projector.Projector, "run_pass", lambda _self: projector.PassReport())
                behind = (folder / "Paused kelp plan.md").as_posix()
                await asyncio.to_thread(save, vault_root, behind, SAVED["Paused kelp plan.md"] + "\nThe plan waits again.\n")
                await settled(vault_root, [behind], files=False)
                other = SAVED["Paused kelp plan.md"].replace("---\n", "---\nexomem_id: 00000000-0000-4000-8000-000000000999\n", 1)
                for shape in ("the version before", "an edit by hand"):
                    served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "kelp plan waits"})
                    before = len(logged_searches(log))
                    oracle = await python_search(client, {"query": "kelp plan waits"})
                    [row] = logged_searches(log)[before:]
                    assert behind in [hit["path"] for hit in row["top_k"]], shape
                    same_search(oracle, served, row, shape)
                    (vault_root / behind).write_text(other, encoding="utf-8")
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
    for _ in range(1200):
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
            await asyncio.to_thread(save, vault_root, "Outside/hull-log.md", "# Hull log\n\nBarnacles scraped off.\n")
            await asyncio.to_thread(save, vault_root, f"{FOLDER}/Careen berth.md", file_page(
                302, "Careen berth", "See [[Outside/hull-log]].\n\n## Relations\n\n- supports: [[Outside/hull-log]]"))
            cards = [await filed(vault_root, name, held) for name, held in DATASETS.items()]
            await settled(vault_root, [*pages, *cards])
            for name in SCENES:
                (vault_root / KEPT / "video/regatta.mp4.frames" / name).write_bytes(b"")
            survey = await python_search(client, {"query": "breakwater survey", "limit": 1})
            await call(client, "manage_memory", {"operation": "records.create", "arguments": {
                "manifest_path": SIGHTINGS, "manifest_text": CARGO, "why": "Invented sightings.", "scaffold": True}})
            for label in ("crate", "barrel", "spar", "oar"):
                await call(client, "add_record", {"collection": SIGHTINGS, "why": "An invented sighting.",
                                                  "item": {"label": label, "page": survey["hits"][0]["ref"]}})
            await settled(vault_root, [*pages, SIGHTINGS])
            monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)  # the citations read what it holds
            await linked(vault_root)
            await python_search(client, {"query": "supplier"})  # brings the index of dataset values up to date

            wrong, leads = {}, {}
            fields, linked_by, orders, passages, steps, moments = set(), {}, {}, [], [], {}
            detailed = [({**args, "detail": "full"}, None) for args, reason in KEPT_SEARCHES if reason is None]
            for args, reason in (*KEPT_SEARCHES, *detailed):
                shape = json.dumps(args)
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                [row] = logged_searches(log)[before:]
                leads[args["query"]] = next((hit["path"] for hit in row["top_k"]), "")
                fields |= {field for hit in oracle["hits"] for field in hit}
                orders[shape] = ["id" not in hit for hit in oracle["hits"]]
                steps.append(json.dumps(oracle.get("next_action")))
                moments |= {(args["query"], name): hit[name] for hit in oracle["hits"] for name in MOMENTS if name in hit}
                passages += [hit["passage"]["text"] for hit in oracle["hits"] if "id" not in hit]
                linked_by |= {hit["title"]: hit["graph"].get("history") for hit in oracle["hits"] if "graph" in hit}
                try:
                    if reason is None:
                        same_search(oracle, served, row, shape)
                    else:
                        assert (served.status, served.reason, served.reply) == ("not_served", reason, None), oracle
                except AssertionError as error:
                    wrong[shape] = str(error)[:1500]
            assert not wrong, "\n\n".join(f"{shape}: {error}" for shape, error in wrong.items())
            wanted = {"media_type", "cited_by", "superseded_by", "label", "capture_date_source", "pictures",
                      "pictures_truncated", "passage", "signals", *MOMENTS}
            assert wanted <= fields, "the searches reach every field that a file or a link adds"
            assert orders['{"query": "winch oiled spring"}'][:2] == [False, True], "a page, then a dataset"
            for shown in ("\n\u2026\n", "rendering truncated", "accounts.4: 1000.0", "cargo.1: slate tiles", "vessel: Cutter Dunlin"):
                assert any(shown in passage for passage in passages), shown
            assert any('"start_sec": 85' in step for step in steps), "the step that plays a recording starts at its line"
            assert moments["yawl capsizes", "scene_match_at"] == "0:48", moments
            assert moments["harbor deliveries", "scene_frame"].endswith("frame-1.png"), moments
            assert moments["keeper slept", "matched_part"] == 2, moments
            assert TALKS in leads["foreman wants a second hoist"], "a transcript leads the note that cites it"
            sheds = {shed: linked_by.get(f"{shed} shed", "unlinked") for shed in SHEDS}
            assert (sheds["Grey"], sheds["Red"]) == (True, None), sheds

            # The graph can lead from a page to a note outside the managed folder.
            args, before = {"query": "careen berth"}, len(logged_searches(log))
            served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            oracle = await python_search(client, args)
            [row] = logged_searches(log)[before:]
            if any(hit["path"].startswith("Outside/") for hit in row["top_k"]):
                assert (served.status, served.reason) == ("not_served", "page_unported"), oracle
            else:
                same_search(oracle, served, row, "a link to a note outside")
                assert "Outside/hull-log.md" in {record["path"] for record in served.records}, "the door decides its release too"

            # Python reads no file that has a second hard link, as it reads none behind a mount: no hit shows its values.
            args, card = {"query": "winch oiled spring"}, cards[list(DATASETS).index("voyages.json")]
            os.link(vault_root / card.removesuffix(".md"), vault_root.parent / "voyages.json")
            reply = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            oracle = await python_search(client, args)
            assert oracle["hits"] and all("id" in hit for hit in oracle["hits"]), oracle
            assert (reply.status, reply.reason) == ("not_served", "dataset_values")

            # The index still holds the old words of a part whose file changed, so a hit would quote neither text.
            part = vault_root / KEPT / "papers/.long-log.pdf.parts/part-02.md"
            part.write_text(part.read_text(encoding="utf-8").replace("slept", "rowed"), encoding="utf-8")
            reply = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "keeper slept"})
            assert (reply.status, reply.reason) == ("not_served", "projection_behind")

    asyncio.run(scenario())


@pytest.mark.timeout(400)
def test_no_search_is_answered_from_a_source_that_another_page_replaced(vault_root, engine):  # noqa: F811
    """A person replaces a Source to take words back. The engine must not show the old page as a hit, as a neighbour of
    one, or by its title in a link of another page. The page that replaced it must take its place, also in a search for
    one page."""
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)
    told, bell = "Fee as first told", f"{FOLDER}/Quay bell.md"

    async def scenario():
        async with serving() as client:
            async def tool(name: str, args: dict) -> dict:
                reply = (await client.call_tool(name, args, raise_on_error=False)).structured_content
                assert "error" not in reply, reply
                return reply

            named: list[set[str]] = []

            async def asked(query: str, **args) -> tuple[list[str], str]:
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": query, **args})
                assert served.reason is None, (query, args, served)
                named.append({record["path"] for record in served.records})
                return [hit["title"] for hit in served.reply["hits"]], json.dumps(served.reply)

            for name, args in PAGES:
                await tool(*public_call(name, args))
            source = {"source_kind": "session", "content": "The lantern fee is twelve marks. Paid to the pilot."}
            first = await tool("save_source", {"title": told, **source})
            old = await tool("read_page", {"page": first["path"]})
            link = f"[[{first['path'].removesuffix('.md')}]]"
            await asyncio.to_thread(save, vault_root, bell, file_page(
                301, "Quay bell", f"See {link}: the bell rang at dawn.\n\n## Relations\n\n- supports: {link}\n", type="insight"))
            await settled(vault_root, [first["path"], bell])
            assert (await asked("lantern fee", limit=1))[0] == [told]
            assert told in (await asked("", limit=100))[0], "control: the page is in the list before it is replaced"
            titles, reply = await asked("bell rang dawn")
            assert told in titles and f"[[{told}]]" in reply, "control: a neighbour, and the title of a link"
            titles, reply = await asked("bell rang dawn", types=["insight"])
            assert told not in titles and f"[[{told}]]" in reply and first["path"] in named[-1], (
                "the door decides the release of a page whose title a link shows")

            second = await tool("save_source", {
                "title": "Lantern fee", "source_kind": "session", "content": "The lantern fee is ten marks.",
                "options": {"correction": {"supersedes": old["ref"], "expected_hash": old["content_hash"], "reason": "It was ten."}}})
            await settled(vault_root, [first["path"], second["path"]])
            assert (await asked("lantern fee", limit=1))[0] == ["Lantern fee"]
            for query, args in (("lantern fee", {}), ("twelve marks to the pilot", {}), ("bell rang dawn", {}),
                                ("bell rang dawn", {"types": ["insight"]}), ("", {"limit": 100})):
                titles, reply = await asked(query, **args)
                assert told not in reply, (query, args)
                assert link in reply or "Quay bell" not in titles, "the link stays as it was stored"

            # The row that names the page by its id can be wrong, and the page itself still says which one it is.
            with closing(sqlite3.connect(connection.store_path(vault_root))) as store, store:
                store.execute("UPDATE identities SET status = 'missing', exomem_id = NULL WHERE path = ?", (first["path"],))
            served = await asyncio.to_thread(engine_search, engine_client, vault_root, {"query": "lantern fee"})
            assert (served.reason, served.reply) == ("replaced", None)

    asyncio.run(scenario())


@pytest.mark.parametrize("given", [
    {"nope": None}, {"options": {"nope": None}}, {"temporal": None}, {"options": {"scope": None}},
    {"file_types": ["image"], "options": {"file_types": None}},
], ids=["a_name", "an_option", "a_setting_as_a_name", "the_scope", "one_kind_of_file_twice"])
def test_a_null_that_python_refuses_is_not_answered_by_the_engine(vault_root, engine, given):  # noqa: F811
    """Catches an engine that takes every null for an argument not given. The caller of a misspelled one would get an
    answer without what it asked for, where Python names the mistake."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def scenario():
        async with serving() as client:
            await settled(vault_root, [(await call(client, *PAGES[0]))["path"]])
            args = {"query": "breakwater"}
            known = {**args, "types": None, "detail": None, "options": {"rerank": None}}
            shown = (await client.call_tool("search_memory", known, raise_on_error=False)).structured_content
            assert [hit["title"] for hit in shown["result"]["hits"]] == ["Breakwater survey"], shown
            control = await asyncio.to_thread(engine_search, engine_client, vault_root, known)
            assert (control.status, control.reason) == ("served", None)
            oracle = await client.call_tool("search_memory", args | given, raise_on_error=False)
            assert oracle.structured_content["result"]["error"]["code"] == "INVALID_ARGUMENT", oracle
            ours = await asyncio.to_thread(engine_search, engine_client, vault_root, args | given)
            assert (ours.status, ours.reason, ours.reply) == ("not_served", "args_unported", None)

    asyncio.run(scenario())


async def with_a_collection(client, root: Path) -> None:
    """Give the vault what nearly every one has. The release gate then acts, so Python looks for more hits than it shows
    and judges each one before it leaves."""
    made = await client.call_tool("manage_memory", {"operation": "records.create", "arguments": {
        "manifest_path": "Knowledge Base/Records/Cargo/_collection.md", "manifest_text": CARGO, "why": "Invented sightings.",
        "scaffold": True}})
    assert "error" not in made.structured_content, made
    assert egress.gate_state(root)[1], "control: the gate acts"


def test_the_engine_answers_no_search_of_a_caller_with_restrictions(vault_root, engine):  # noqa: F811
    """Catches an engine that answers a caller other than the unrestricted owner. Its previews leave half a link out,
    and such a caller must get the plain cut, which the worker makes and the release gate reads."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    args = {"query": "breakwater"}

    def asked(change) -> read_engine_client.EngineReply:
        frame = owner_frame(vault_root)
        frame["state"]["search"] = read_engine_search_state.search_frame_state(vault_root)
        return engine_client.request("search", args, **{**frame, "principal": change(frame["principal"])})

    async def scenario():
        async with serving() as client:
            await settled(vault_root, [(await call(client, *PAGES[0]))["path"]])
            control = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            assert (control.status, control.reason) == ("served", None)
            for change, reason in (
                (lambda who: {**who, "is_owner": False}, "not_owner"),
                (lambda who: {**who, "ceiling": {**who["ceiling"], "denied_scope_ids": ["s"]}}, "connector_boundary"),
            ):
                refused = await asyncio.to_thread(asked, change)
                assert (refused.status, refused.reason, refused.reply) == ("not_served", reason, None)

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
    # No registry names this status, so the page is live, and its link still supports a person.
    f"{FOLDER}/Crane report.md": file_page(
        208, "Crane report", "The tall rigger moved the crane. See [[Marta Vane]].", type="insight", status="waiting for paint"),
    f"{FOLDER}/Dive log.md": file_page(
        209, "Dive log", "The crane went under.\n\n## Relations\n\n- supports: [[Ingrid Holm]]", type="insight"),
    # A search does not read the words that the extraction withheld, but they still describe the page's people.
    f"{FOLDER}/Slip drawing.png.md": file_page(
        210, "Slip drawing", extracted("A colleague drew this.", "The welder signed it.") + "\nSee [[Ingrid Holm]].",
        media_type="image", evidence_file=f"{FOLDER}/Slip drawing.png"),
}
#: Searches that ask for someone or something, each with whether Python names anything in answer to it.
ASKED = (
    ("who is Marta Vane", True), ("the colleague marte who runs the crane", True), ("two colleagues at the crane", True),
    ("the rigging colleague of the crane", True), ("the diver among my colleagues", True), ("supplier Brightwater", True),
    ("three friends of the zeppelin", True), ("colleague Oskar Lind", True), ("which firm does Ingrid Holm know", True),
    ("Jon\u00e1\u0161 the harbor colleague", True), ("someone unheard of", False), ("whose crane report", True),
    ("the colleagues Marta Vane and Ingrid Holm", True), ("the welding colleague", True),
    ("the colleague Ingrid  Holm", True), ("the colleague Ingrid\n  Holm", True),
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
                await with_a_collection(client, vault_root)
            for path, text in PEOPLE.items():
                await asyncio.to_thread(save, vault_root, path, text)
            # A dataset is a hit too: it moves the places that the answer gives as its evidence.
            card = await filed(vault_root, "contacts.json", [{"name": "Marta Vane", "post": "harbor"}])
            await settled(vault_root, [*PEOPLE, card])
            # Until the service has its corpus, Python says that it cannot count what cites a page. The engine counts at once.
            monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
            await asyncio.to_thread(semantic_contract.build_corpus_context, vault_root)

            async def named() -> None:
                for _ in range(600):  # a running service reads the hub pages beside the first search
                    if "referents" in await python_search(client, {"query": ASKED[0][0]}):
                        return
                    await asyncio.sleep(0.1)

            await named()
            # Until it has the names of the pages, a running service shows an excerpt with its links as they are stored.
            await asyncio.to_thread(find.await_query_resolver_build, vault_root, 60)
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
            assert "referents" in await same_deep_search(client, engine_client, vault_root, log, {"query": ASKED[0][0]})
            shown = json.dumps(held)
            assert ("reasons" in shown) != gated, shown
            assert gated or {kind for kind in ("exact_name", "fuzzy_name", "graph") if kind not in shown} == set(), shown

            # A statement speaks for nobody, so beside statements the names alone tell who is meant.
            monkeypatch.setenv("EVERMATTER_DISABLE_CORPUS_CACHE", "1")  # as during the other writes of this test
            facts = f"{FOLDER}/Crew facts.md"
            await asyncio.to_thread(save, vault_root, facts, file_page(
                211, "Crew facts", "- [fact] A colleague runs the crane for Marta Vane\n- [fact] The harbor firm pays", type="insight"))
            await settled(vault_root, [facts])
            await named()
            beside: Counter = Counter()
            for query, options in itertools.product((query for query, _ in ASKED), ({"result_level": "unit"}, {"categories": ["fact"]})):
                args = {"query": query, "options": options}
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                oracle = await python_search(client, args)
                assert served.status == "served", (served.reason, args, oracle)
                assert json.dumps(served.reply) == json.dumps(oracle), args
                block = oracle.get("referents", {})
                entities = [*block.get("resolved", []), *block.get("candidates", [])]
                assert [json.loads(record["fragment"]) for record in served.records] == [*oracle["hits"], *entities], args
                beside["named"] += bool(entities)
                beside["with a statement"] += bool(entities and oracle["hits"])
            assert min(beside["named"], beside["with a statement"]) > 3, f"control: {beside}"

    asyncio.run(scenario())


def test_the_engines_word_vectors_are_the_workers_own_words():
    """The engine's unit test compares its words with this file. A stale file would let the two cut words apart."""
    for line in VECTORS.read_text(encoding="utf-8").splitlines():
        text, indexed, asked = line.split("\t")
        assert " ".join(bm25.tokenize(text)) == indexed, text
        assert " ".join(bm25.tokenize(text, query=True)) == asked, text


@pytest.mark.parametrize("seed", [4127, 5303])
def test_drawn_rest_searches_match_python(vault_root, engine, monkeypatch, seed):  # noqa: F811
    """Compare ordered JSON from the real REST facade and the engine, and prove the hit records match."""
    verify_rest_searches(vault_root, engine, monkeypatch, seed, page_count=24, requests=120)


@pytest.mark.skipif(os.environ.get("EVERMATTER_TIME_REST_SEARCH") != "1", reason="opt-in 10,000-page timing")
@pytest.mark.timeout(1800)
def test_time_rest_search_on_ten_thousand_pages(vault_root, engine, monkeypatch):  # noqa: F811
    verify_rest_searches(vault_root, engine, monkeypatch, 4127, page_count=10_000, requests=60)


def verify_rest_searches(root, engine, monkeypatch, seed, *, page_count, requests):  # noqa: F811
    from math import ceil

    from test_recall_parity import seed as write_pages

    from evermatter import cli_ops, server_rest
    from evermatter.governance.principal import owner_principal, request_scope

    print(f"REST search seed={seed}, invented pages={page_count}, requests={requests}", flush=True)
    rng = random.Random(seed)
    folder = kbdir.managed_root(root).relative_to(root) / "Notes" / "Insights"
    pages = {
        str(folder / f"Veldrin {n:05d}.md"): file_page(
            n + 1, f"Veldrin {n:05d}", f"Pevran{n:05d} {rng.choice(('ulvren', 'selvarn', 'dolvrin'))}.",
            type="insight", updated=f"2025-02-{n % 28 + 1:02}",
        )
        for n in range(page_count)
    }
    # A link that the reply does not show, one that it shows, a replaced page, and links that no release record can name.
    beside = " ".join(["Plain ballast words stand here."] * 40)
    linked = {
        "Tarvel": (f"Tarvel stands first. {beside} [[Veldrin 00001]] and [[No such chart]].", {}, []),
        "Morvel": ("Morvel follows [[Veldrin 00001|the chart]].", {}, ["Veldrin 00001"]),
        "Dorvel": ("Dorvel was replaced.", {"status": "superseded", "superseded_by": ["[[Veldrin 00002]]"]}, ["Veldrin 00002"]),
        "Sorvel": ("Sorvel follows [[No such chart]].", {}, None),
        "Corvel": ("Corvel is kept [elsewhere](https://charts.example/corvel).", {}, None),
        "Norvel": ("Norvel has a link in its title alone.", {}, ["Veldrin 00003"]),
    }
    titles = {"Norvel": "Norvel beside [[Veldrin 00003]]"}
    for at, (word, (body, front, _)) in enumerate(linked.items()):
        text = file_page(page_count + at + 1, titles.get(word, f"{word} ledger"), body, type="insight", **front)
        # A heading without the title's link, so that the excerpt shows none.
        pages[str(folder / f"{word} ledger.md")] = text.replace(f"\n# {titles.get(word)}\n", f"\n# {word} ledger\n")
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "fixture-veldrin-key")
    monkeypatch.setenv("EVERMATTER_DISABLE_CLIP", "1")
    app = server_module.build_server(require_auth=False)
    command = next(command for command in commands.product_commands_for("rest") if command.name == "ask_memory")
    _, socket_path = engine
    engine_client = read_engine_client.ReadEngineClient(socket_path)
    engine_client.reopen_store(1)

    auth = {"Authorization": "Bearer fixture-veldrin-key"}

    async def compare(client, body, refused=None):
        started = time.perf_counter()
        response = await client.post("/api/search_memory", json=body, headers=auth)
        python_ms = 1000 * (time.perf_counter() - started)
        assert response.status_code == 200, (body, response.text)
        with capabilities.active_surface(server_rest.surface()), request_scope(owner_principal(surface="rest")):
            served = engine_search(engine_client, root, cli_ops.coerce(command.params, body), rest=True)
        if refused:
            assert not served.served and served.reason == refused, (body, served.reason, response.text)
            return None
        assert served.served, (body, served.reason, response.text)
        expected = response.json()["data"]
        assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(expected, ensure_ascii=False), body
        for hit in expected["hits"]:
            assert any(row["path"] == hit["path"] and json.loads(row["fragment"]) == hit
                       for row in served.records), hit
        return python_ms, served

    async def run():
        async with Client(app) as setup:
            primer = await call(setup, "create_note", {
                "title": "Yelvarn marker", "type": "insight", "unlinked_reason": "standalone",
                "content": "## Observations\n- [operating constraint] Keep the marker green.",
            })
            await asyncio.to_thread(write_pages, root, pages)
            await settled(root, [*pages, primer["path"]], files=False)
            transport = ASGITransport(app=app.http_app(middleware=server_module.http_middleware(app)))
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                return await draw(client)

    async def draw(client):
        await compare(client, {"query": "Pevran00000", "detail": "compact", "limit": 1, "mode": "hybrid"})
        for word, (_, _, named) in linked.items():
            body, refused = {"query": word.lower(), "limit": 1}, "search_rest_links_unported" if named is None else None
            answer = await compare(client, body, refused)
            if answer:
                assert {str(folder / f"{word} ledger.md"), *(str(folder / f"{page}.md") for page in named)} == {
                    row["path"] for row in answer[1].records}, word
        timers, hits, misses = [], 0, 0
        for _ in range(requests):
            tag = f"pevran{rng.randrange(page_count):05d}"
            query = rng.choice((tag, tag.upper(), f'"{tag}"', "zornav", tag + " " + "veldrin"))
            # REST coerces a string limit and treats null as a missing field before the engine sees it.
            limit = rng.choice((1, 2, "03", None, 5))
            body = {"query": query, "limit": limit, "detail": rng.choice(("compact", None)),
                    "mode": rng.choice(("hybrid", None))}
            python_ms, served = await compare(client, body)
            engine_ms, count = served.timings["wall_ms"], len(served.reply["hits"])
            hits += bool(count)
            misses += not count
            timers.append((python_ms, engine_ms))
        assert hits and misses
        return timers

    timers = asyncio.run(run())
    for reader, times in zip(("Python REST", "engine"), zip(*timers, strict=True), strict=True):
        print(f"{reader}: median={statistics.median(times):.3f} ms, "
              f"p95={sorted(times)[ceil(0.95 * len(times)) - 1]:.3f} ms", flush=True)


@pytest.mark.parametrize("seed", [6173, 8641])
def test_search_limits_below_one_keep_the_worker_slice(vault_root, engine, tmp_path, monkeypatch, seed):  # noqa: F811
    print(f"search limit seed {seed}, 120 draws")
    rng = random.Random(seed)
    asker = read_engine_client.ReadEngineClient(engine[1])
    asker.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    log = tmp_path / "log" / "queries.jsonl"

    async def scenario():
        async with serving() as client:
            await call(client, *PAGES[0])
            words = ("brattice", "cordage", "marlinspike", "pintle")
            paths = []
            for at in range(12):
                title = f"Rigging folio {at}"
                path = f"{FOLDER}/{title}.md"
                text = file_page(at + 1400, title, " ".join(rng.sample(words, k=2)), type="insight")
                await asyncio.to_thread(save, vault_root, path, text)
                paths.append(path)
            await settled(vault_root, paths)
            assert (await python_search(client, {"query": "brattice", "limit": 1}))["hits"]
            for at in range(120):
                args = {
                    "query": rng.choice((*words, "brattice cordage", "vexillulum")),
                    "detail": rng.choice(("compact", "full")),
                    "limit": rng.choice((0, -1, -2, rng.randint(-500, -3), -(2**63))),
                }
                if rng.randrange(2):
                    args["types"] = rng.choice(([], ["insight"], ["unregistered"]))
                if rng.randrange(2):
                    args["more"] = None
                if rng.randrange(2):
                    args["options"] = {"rerank": False}
                oracle = await python_search(client, args)
                served = await asyncio.to_thread(engine_search, asker, vault_root, args)
                same_search(oracle, served, logged_searches(log)[-1], f"{seed}/{at} {args}")
                assert oracle["hits"] == [] and served.records == []

    asyncio.run(scenario())


@pytest.mark.parametrize("token", ["", "invented", "pc1." + "a" * 64])
def test_a_search_continuation_leaves_its_validation_to_the_worker(vault_root, engine, token):  # noqa: F811
    from evermatter import read_door_search

    asker = read_engine_client.ReadEngineClient(engine[1])
    args = {"query": "brattice", "limit": 0, "more": token}
    # The engine continues the pages that it cut, so the door asks it about every value.
    assert read_door_search.known_refusal({"query": "brattice", "continuation": token}) is None
    answer = engine_search(asker, vault_root, args)
    assert (answer.status, answer.reason, answer.reply, answer.records) == ("not_served", "search_more_unported", None, [])

    async def scenario():
        async with serving() as client:
            oracle = await python_search(client, args)
            assert oracle["error"]["code"] == "INVALID_CONTINUATION", oracle

    asyncio.run(scenario())


def test_the_worker_keeps_a_real_search_continuation_across_the_handback(vault_root, engine):  # noqa: F811
    from test_governance_projected_runtime_lanes import _item, _runtime, _variant

    from evermatter.governance import principal, projection_runtime

    first = _variant(f"{FOLDER}/Pintle chart.md", "1" * 64, "The pintle holds.")
    second = _variant(f"{FOLDER}/Pintle gauge.md", "2" * 64, "The pintle holds.")
    runtime = _runtime((_item(first), _item(second)))
    asked = {
        "query": "pintle", "limit": 1, "scope": "kb", "mode": "keyword", "graph": False,
        "rerank": False, "principal": principal.owner_principal(surface="library"), "purpose": None,
    }
    start = projection_runtime.find_projected_hits(vault_root, runtime, **asked)
    assert start.continuation and len(start.hits) == 1
    asker = read_engine_client.ReadEngineClient(engine[1])
    refused = engine_search(asker, vault_root, {"query": "pintle", "limit": 1, "more": start.continuation})
    assert (refused.status, refused.reason, refused.reply, refused.records) == ("not_served", "args_unported", None, [])
    end = projection_runtime.find_projected_hits(vault_root, runtime, continuation=start.continuation, **asked)
    assert len(end.hits) == 1 and end.continuation is None
    assert {start.hits[0].path, end.hits[0].path} == {first.item_identity, second.item_identity}


@pytest.mark.parametrize("revoked", ["withheld", "deleted"])
def test_a_search_does_not_name_a_page_taken_back(vault_root, engine, revoked):  # noqa: F811
    from evermatter import access

    asker = read_engine_client.ReadEngineClient(engine[1])
    asker.reopen_store(1)
    title = "Pintle ledger"
    path = f"{FOLDER}/{title}.md"

    async def scenario():
        async with serving() as client:
            await call(client, *PAGES[0])
            await asyncio.to_thread(save, vault_root, path, file_page(
                339, title, "The brattice needs two pins.", type="insight"))
            await settled(vault_root, [path])
            args = {"query": "brattice", "limit": 1}
            first = await asyncio.to_thread(engine_search, asker, vault_root, args)
            assert first.served, first
            assert [hit["title"] for hit in first.reply["hits"]] == [title]
            assert [record["path"] for record in first.records] == [path]

            if revoked == "withheld":
                rules = kbdir.managed_root(vault_root) / access.ACCESS_FILENAME
                rules.write_text("excluded: [Notes/Insights]\n", encoding="utf-8")
            else:
                governance = policy.governance_root(vault_root)
                scope = "01ARZ3NDEKTSV4RRFFQ69G5FAW"
                rules = []
                for folder, text in (
                    ("scopes", f'id: {scope}\nname: Removed\npaths: ["Notes/Insights/**"]\n'),
                    ("rules", f'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["{scope}"]\naudience: external\nceiling: 0\n'),
                ):
                    (governance / folder).mkdir()
                    rule = governance / folder / "removed.yaml"
                    rule.write_text(f"governance_version: 1\n{text}", encoding="utf-8")
                    rules.append(rule)
                deletion = lifecycle.begin_deletion(vault_root, source_rel=path, trash_rel="Knowledge Base/_trash/Pintle ledger.md")
                for rule in rules:
                    rule.unlink()
                    rule.parent.rmdir()
                assert deletion.tombstone_path is not None
                assert lifecycle.is_tombstoned_in(lifecycle.tombstoned_paths(vault_root), path)

            for limit in (0, -1, 1):
                refused = await asyncio.to_thread(engine_search, asker, vault_root, {**args, "limit": limit})
                assert (refused.reason, refused.reply, refused.records) == ("governance", None, [])
            assert (await python_search(client, args))["hits"] == []

    asyncio.run(scenario())


def test_a_search_within_a_project_counts_the_matches_of_none(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """Catches a count that Python does not make: with the pages of another project, without the page that replaced a match,
    or past the limit. The generator (`test_search_hunt.py`) seldom draws a replaced page and its successor."""
    client_engine = read_engine_client.ReadEngineClient(engine[1])
    client_engine.reopen_store(1)
    log = tmp_path / "log" / "queries.jsonl"
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(log.parent))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    pages = {title: file_page(5000 + at, title, body, **{"type": "insight"} | front) for at, (title, body, front) in enumerate((
        ("Harbor fee", "A vestrel at the harbor.", {"project": "harbor"}),
        ("Quay fee", "A vestrel at the quay.", {"project": "quay"}),
        ("Vestrel plan", "The plan of the berth.", {"tags": ["berth"]}),
        ("Old vestrel plan", "The former plan.", {"status": "superseded", "superseded_by": ["[[Lantern rack]]"]}),
        ("Second old vestrel plan", "Another one.", {"status": "superseded", "superseded_by": [f"[[{FOLDER}/Former rack]]"]}),
        ("Former rack", "A rack.", {"status": "superseded", "superseded_by": ["[[Lantern rack]]"]}),
        ("Lost vestrel plan", "A third.", {"status": "superseded", "superseded_by": ["[[No such page]]"]}),
        ("Lantern rack", "Where the lamps hang.", {}),
        ("Winch notes", "The crane turns when the tide is low.", {"type": "pattern"}),
    ))}

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {"title": "First slip", "type": "insight", "unlinked_reason": "standalone",
                       "content": "## Observations\n- [finding] A slip was kept."})
            for title, text in pages.items():
                await asyncio.to_thread(save, vault_root, f"{FOLDER}/{title}.md", text)
            await settled(vault_root, [f"{FOLDER}/{title}.md" for title in pages])

            async def counted(query: str, **more) -> int:
                args = {"query": query, "projects": ["harbor"], **more}
                served = await asyncio.to_thread(engine_search, client_engine, vault_root, args)
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                same_search(oracle, served, logged_searches(log)[before], json.dumps(args))
                found = re.search(r"At least (\d+) more", oracle.get("notice", ""))
                return int(found[1]) if found else 0

            assert await counted("vestrel plan") == 5, "four pages with the words and the page that replaced two of them"
            assert await counted("vestrel plan", limit=2) == 2
            assert await counted("vestrel plan", limit=1) == 1
            for exact in ('"vestrel plan"', "vestrel"):
                assert await counted(exact) == 4, "an exact search counts no page that replaced another"
            assert await counted("vestrel plan", tags=["berth"]) == 1
            assert await counted("tide crane") == 1, "no page holds these words in this order"
            assert await counted("tide crane", types=["insight"]) == 0
            assert await counted("vestrel plan", projects=["harbor", "quay"], options={"scope": "vault"}, detail="full") == 5

    asyncio.run(scenario())


@pytest.mark.parametrize("detail", ["compact", "full"])
def test_unit_shortcuts_match_the_worker(vault_root, engine, tmp_path, monkeypatch, detail):  # noqa: F811
    import random

    from evermatter import read_door_search
    from evermatter.vault_store import media as store_media

    client_engine = read_engine_client.ReadEngineClient(engine[1])
    client_engine.reopen_store(1)
    log = tmp_path / "log" / "queries.jsonl"
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(log.parent))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    seed = 12017 if detail == "compact" else 12018
    print(f"Unit search seed {seed}, {detail}")
    rng = random.Random(seed)
    folder = kbdir.managed_root(vault_root).relative_to(vault_root) / "Insights"
    paths = [(folder / f"Vestrol sounding {at:02}.md").as_posix() for at in range(12)]

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {"title": "Veltrin marker", "type": "insight",
                       "unlinked_reason": "standalone", "content": "- [fact] A marker."})
            writes = []
            for at, path in enumerate(paths):
                title = f"Vestrol sounding {at:02}"
                body = (
                    f"- [finding, risk] Zindle {rng.choice(('moors', 'drifts'))} at marker {at}. ^zindle\n"
                    f"- [fact] Borvic stays at marker {at}.\n\n"
                    "## Decision\n\n"
                    f"- id: plan\n\nNeralin moves before dusk at marker {at}.\n"
                )
                front = dict(type="insight" if at % 2 else "pattern",
                             tags=["zindle" if at % 3 else "borvic"],
                             updated=f"2025-02-{2 + at // 2:02}")
                if at:
                    front["project"] = "zindle" if at % 2 else "borvic"
                writes.append(vault.PlannedWrite(path=vault_root / path,
                              content=file_page(4000 + at, title, body, **front)))
            special = (folder / "Fervin gate.md").as_posix()
            writes.append(vault.PlannedWrite(path=vault_root / special, content=file_page(
                4200, "Fervin gate", "## Open question\n\n- category: design, constraint\n\nWhy does Fervin creak?",
                type="insight")))
            broad = (folder / "Fervin entries.md").as_posix()
            writes.append(vault.PlannedWrite(path=vault_root / broad, content=file_page(
                4201, "Fervin entries", "\n".join(f"- [fernal] Fervin entry {index}." for index in range(65)),
                type="insight")))
            await asyncio.to_thread(store_media.on_store_thread, vault_root,
                                    lambda: vault.batch_atomic_write(writes, vault_root=vault_root))
            await settled(vault_root, [*paths, special, broad])

            async def agree(args):
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                assert "error" not in oracle, (args, oracle)
                served = await asyncio.to_thread(engine_search, client_engine, vault_root, args)
                assert (served.status, served.reason) == ("served", None), (args, oracle, served)
                assert json.dumps(served.reply) == json.dumps(oracle), (args, oracle, served.reply)
                [logged] = logged_searches(log)[before:]
                assert served.intents == [{"kind": "query_log", **logged}], args
                assert read_door_search.logged_paths(served) == [hit["parent_path"] for hit in oracle["hits"]]
                assert [(record["path"], record["unit"], json.loads(record["fragment"])) for record in served.records
                        if record["fragment"]] == [
                    (hit["parent_path"], hit["unit_ref"], hit) for hit in oracle["hits"]
                ]
                assert {record["path"] for record in served.records} == {hit["parent_path"] for hit in oracle["hits"]}
                return oracle

            for query, options, count in [
                ("zindle", {"categories": ["findings"]}, 12),
                ("zindle", {"categories": ["risk"], "kinds": ["observation"]}, 12),
                ("zindle", {"categories": ["risk"], "kinds": ["decision"]}, 0),
                ("neralin", {"kinds": ["decision"]}, 12),
                ("neralin", {"categories": ["decision"]}, 12),
            ]:
                oracle = await agree({"query": query, "options": options, "detail": detail, "limit": 16})
                assert len(oracle["hits"]) == count, options
            assert not (await agree({"query": "zindle", "options": {"categories": ["risk"]}, "tags": [" zindle"], "detail": detail}))["hits"]
            [rich] = (await agree({"query": "fervin", "options": {"categories": ["constraint"], "kinds": ["open question"]},
                                   "detail": detail}))["hits"]
            assert rich["categories"] == ["design", "constraint"]
            assert len((await agree({"query": "fervin", "options": {"categories": ["fernal"]}, "limit": 1, "detail": detail}))["hits"]) == 1
            short = {"query": "zindle", "projects": ["zindle"], "detail": detail, "options": {"categories": ["risk"]}}
            assert "At least 1 more match belongs to no project" in (await agree(short))["notice"]
            for _ in range(110):
                categories, kinds = rng.choice([
                    (["risk"], None), ([" FINDINGS "], ["Observation"]), (None, ["decision"]),
                    (["fact"], ["decision"]), (["decision", "risk"], []), (["zindle"], None),
                ])
                options = {"categories": categories, "kinds": kinds, "rerank": False}
                options |= rng.choice(({}, {"mode": "hybrid"}))
                query = rng.choice(["zindle", "drifting zindle", '"moves before"'])
                args = {"query": query, "options": options, "detail": detail, "limit": rng.choice([1, 4, 15])}
                if rng.randrange(2):
                    args["types"] = rng.choice([[], [" INSIGHT "], ["pattern"]])
                if rng.randrange(2):
                    args["tags"] = rng.choice([[], ["ZINDLE"], ["borvic"]])
                if rng.randrange(2):
                    args["projects"] = rng.choice([[], [" zindle "], ["borvic"]])
                await agree(args)

    asyncio.run(scenario())


def seed_people(root: Path, members: dict[int, list[str]]) -> None:
    """Name groups and add detections with the real schema. Search must not read the vectors."""
    with closing(face_store.connect_people(root)) as names, names:
        names.executemany("INSERT INTO people VALUES (?, ?, ?)", [
            (number, name, face_store.fold_name(name))
            for number, name in enumerate(("Vessika", "Orrun", "Þelvik", "Murrik"), 1)
        ])
        for group, person in enumerate((1, 2, 1, 3, 4), 1):
            names.execute("INSERT INTO groups VALUES (?, '', x'', 0)", (group,))
            names.execute("INSERT INTO group_people VALUES (?, ?)", (group, person))
    with closing(face_store.connect_index(root)) as index:
        face_store.record_opt_in(index, at="2025-03-01", surface="cli")
        with index:
            index.executemany(
                "INSERT INTO faces (page, frame_ts, x, y, width, height, score, model_id, vector, group_id) "
                "VALUES (?, ?, 0, 0, 1, 1, 1, '', x'', ?)",
                ((path, 4.0 if path.endswith(".mp4") else None, group)
                 for group, paths in members.items() for path in paths),
            )


def media_note(original: str, at: int) -> str:
    name = Path(original).stem
    kind = "video" if original.endswith(".mp4") else "image"
    word = "Lantern" if at % 2 else "Shingle"
    return file_page(at + 100, name, f"{word} on the quay.", updated=f"2025-03-{1 + at % 3:02d}",
                     media_type=kind, evidence_file=original)


@pytest.mark.parametrize("seed", [28419, 79561])
def test_search_by_people_matches_the_worker(vault_root, engine, monkeypatch, tmp_path, seed):  # noqa: F811
    """Exercise face membership, video keyframes, folded duplicate names, ordering and complete release records."""
    from test_recall_parity import seed as save_pages

    rng = random.Random(seed)
    print(f"people search seed={seed}")
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    log = tmp_path / "log" / "queries.jsonl"
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    folder = kbdir.managed_root(vault_root).relative_to(vault_root) / "Sources" / "Photos"
    originals = [(folder / f"Inlet {at:02d}.{('mp4' if at % 3 == 0 else 'jpg')}").as_posix() for at in range(12)]
    saved = {original + ".md": media_note(original, at) for at, original in enumerate(originals)}
    shared, single, video = originals[1], originals[2], originals[0]
    saved[shared + ".md"] += "\nSee [[Inlet 03]].\n"
    saved[single + ".md"] += "\n" + "[[Inlet 03]] " * 40 + "\n"  # the preview's cut falls in a link
    groups = {1: [shared, shared], 2: [shared, *originals[4:7]], 3: [single, *originals[8:11]], 4: [video]}
    fixed = [
        ({"people": ["Vessika", "Orrun"], "detail": "full"}, [shared]),
        ({"people": ["  ＶＥＳＳＩＫＡ ", "vessika"], "detail": "full", "limit": 1}, [originals[8]]),
        ({"people": ["  ÞELVIK "], "query": "   "}, [video]),
        ({"people": ["Murrik"]}, []),
        ({"people": ["Orrun", "Þelvik"], "query": "quay"}, []),
    ]
    drawn = [
        {"people": rng.sample(["vessika", "ORRUN", "  Þelvik ", "Murrik", "Ｖｅｓｓｉｋａ"], rng.randint(1, 3)),
         "query": rng.choice(["", "  ", "lantern", "shingle", "quay", "cairn"]),
         "limit": rng.randint(1, 8), "detail": rng.choice(["full", "compact"]),
         "options": {"scope": rng.choice(["kb", "vault"]), "rerank": False}}
        for _ in range(120)
    ]

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save_pages, vault_root, saved)
            seed_people(vault_root, groups)
            # The batch bypasses intake, so the engine still needs the schema that proves there is no queued save.
            deferred_index._connect(vault_root, create=True).close()
            await settled(vault_root, saved)
            for args, expected in fixed + [(args, None) for args in drawn]:
                before = len(logged_searches(log))
                oracle = await python_search(client, args)
                if expected is not None:
                    assert [hit["media_file"] for hit in oracle["hits"]] == expected, args
                [row] = logged_searches(log)[before:]
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                same_search(oracle, served, row, f"seed {seed}, {args}")
            for args, reason, error in [
                ({"people": ["Vessika", "Nerzul"]}, "people_unknown", "UNKNOWN_PERSON"),
                ({"people": ["Vessika"], "options": {"mode": "keyword"}}, "people_unported", None),
                ({"people": ["Vessika"], "file_types": ["video"]}, "people_unported", None),
                ({"people": ["Vessika"], "limit": 0}, "people_unported", None),
            ]:
                oracle = await python_search(client, args)
                assert (oracle.get("error") or {}).get("code") == error, oracle
                served = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
                assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args
            seed_people_depth = [(f"{folder.as_posix()}/Other {at}.jpg", 1) for at in range(65)]
            with closing(face_store.connect_index(vault_root)) as index, index:
                index.executemany(
                    "INSERT INTO faces (page, x, y, width, height, score, model_id, vector, group_id) "
                    "VALUES (?, 0, 0, 1, 1, 1, '', x'', ?)", seed_people_depth)
                face_store.advance_generation(index)
            limited = await asyncio.to_thread(engine_search, engine_client, vault_root,
                                              {"people": ["Vessika"], "limit": 1})
            assert (limited.reason, limited.reply) == ("people_depth", None)
            if seed == 28419:
                # The shared word rankers must decline before scanning a large unrelated corpus.
                await asyncio.to_thread(save_pages, vault_root, {
                    (folder / f"Ledger {at}.md").as_posix(): "# Soundings\n\nQuay shingle.\n"
                    for at in range(257)
                })
                large = await asyncio.to_thread(engine_search, engine_client, vault_root,
                                                {"people": ["Orrun"], "query": "quay", "limit": 1})
                assert (large.reason, large.reply) == ("people_depth", None)
            with closing(face_store.connect_index(vault_root)) as index:
                face_store.record_opt_out(index)
            args = {"people": ["Orrun"]}
            assert (await python_search(client, args))["error"]["code"] == "FACES_OFF"
            stopped = await asyncio.to_thread(engine_search, engine_client, vault_root, args)
            assert (stopped.reason, stopped.reply) == ("people_store", None)

    asyncio.run(scenario())


def test_search_text_over_every_assigned_scalar(built_engine, tmp_path):  # noqa: F811
    """Python supplies the tables' answers, including context on either side of a scalar."""
    from evermatter import find_results, text_scripts

    path = tmp_path / "question-vectors.jsonl"
    scanner = bm25._scanner()[0]
    table = text_scripts.character_tables()[1]
    assigned = 0

    def vector(text):
        lower = text.lower()
        normal = unicodedata.normalize("NFKC", text.translate(table)).casefold()
        needs_stemmer = any(
            not word.run and text_scripts.uniform_letter_script(word.forms[0]) in bm25._SCRIPT_STEMMERS
            for word in bm25.written_words(text, query=True)
        )
        return json.dumps({
            "text": text, "lower": lower, "fold": text.casefold(), "normal": normal,
            "runs": scanner.findall(normal), "needles": find_results.literal_needles(lower.strip()),
            "units": None if needs_stemmer else bm25.token_units(text, query=True),
        }, ensure_ascii=False)

    with path.open("w", encoding="utf-8") as file:
        for point in range(sys.maxunicode + 1):
            scalar = chr(point)
            if unicodedata.category(scalar) in {"Cn", "Cs"}:
                continue
            assigned += 1
            file.write(vector(f'a{scalar}字 AΣ{scalar}z AΣ{scalar}. "{scalar}z"') + "\n")
        for text in ("ርᎠꭰ", "ǰ Ｎｏ™ x² Ⅳ", "a\u200dz", "a\x1cz", '"a"b', '" " x',
                     "cafe\u0301", "κράτος", "xΣa", "ไทย\ufe0f語", "\u0301ab", "a\u0345", "ẞ"):
            file.write(vector(text) + "\n")

    counts = subprocess.run(
        [built_engine, "prove-search-text", path], capture_output=True, text=True, check=False,
    )
    assert counts.returncode == 0, counts.stderr
    checked, version, stemmer = (int(field.split("=")[1]) for field in counts.stdout.split())
    assert checked + version == assigned + 13
    assert checked > 280_000 and 0 < version < 18_000 and stemmer > 0
    print(f"Unicode {unicodedata.unidata_version} assigned scalars={assigned} {counts.stdout.strip()}")
