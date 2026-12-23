"""Compare the recall of the built read engine with Python's, at one store revision.

Python is the oracle, as in ``test_read_page_parity``. While parts of the packet are missing, the engine refuses every
recall, and a trial asks for the parts that it has, in the room that Python's own packet left them.

``PYTHONPATH=tests pytest -p conftest native/test_recall_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import json
import shutil
import sqlite3
import sys
import time
from contextlib import closing
from difflib import unified_diff
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from _public_call import public_call  # noqa: E402
from test_managed_collections_migration import loopback_coordinator  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    vault_root,  # noqa: F401
)
from test_search_parity import serving, settled  # noqa: E402
from test_vector_search_parity import embedded, install_encoder  # noqa: E402
from test_working_set_carry import seed_ordinary_notes  # noqa: E402
from test_working_set_index import _seed_structure  # noqa: E402

from evermatter import (  # noqa: E402
    agenda,
    capture_carrier,
    commands,
    context_catalogue,
    context_task,
    context_views,
    deferred_index,
    due_state,
    embeddings,
    episode_nudge,
    find,
    hook_cadence_carrier,
    positions,
    read_engine_client,
    read_engine_recall_day,
    read_engine_recall_state,
    read_engine_search_state,
    read_next_action,
    readiness,
    recall_migration,
    recall_summary,
    records_digest,
    sensed_model,
    skills_context,
    state_migration,
    state_paths,
    subject_records,
    upkeep,
    vault,
    vocabulary_delta,
    working_set_index,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, connection  # noqa: E402
from evermatter.governance.principal import (  # noqa: E402
    library_scope,
    owner_principal,
    request_scope,
)
from evermatter.vault_store import importer  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(550)

NOTES = "Knowledge Base/Notes/Insights"
#: Pages that no anchor stands for, which a turn reaches by a title, by rare words, and by a link.
LOOSE = {
    f"{NOTES}/cargo-sled-winter-hazards.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-05\ntopics: [ops]\nsummary: What ice does to runners.\n"
        "---\n\n# Cargo Sled winter hazards\n\n## Summary\n\nIce on the runners. See [[Cargo Sled]].\n",
    f"{NOTES}/quillon-window.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-06\n---\n\n# Quillon Vantry window\n\n## Summary\n\n"
        "The quillon vantry opens at dusk and the vantry shutters stay down.\n",
    f"{NOTES}/old-window.md":
        "---\ntype: insight\nstatus: superseded\nupdated: 2025-01-06\n---\n\n# Old window rule\n\n## Summary\n\n"
        "The brass hinge rule was dropped.\n",
}
#: A page that shares one word of two with a page of `LOOSE`, and that has another name.
SHUTTERS = {
    f"{NOTES}/shutter-paint.md":
        "---\ntype: insight\nstatus: active\nupdated: 2026-09-07\naliases: [Lamp oil order]\n---\n\n# Shutter paint\n\n"
        "## Summary\n\nThe vantry shutters want green paint.\n",
}
TURNS = (
    "What are the Cargo Sled constraints?",
    "What is a good way to spend a quiet afternoon?",
    "Tell me about the Cargo Sled winter hazards.",
    "Does Marit Solheim's freight coordinator ledger for the northern corridor depot track the cargo sled stock"
    " and the winter schedule owner?",
    "when does the quillon vantry open",
    "marit",
    "depot ledger and cargo sled",
    "brass hinge",
    "ordinary note 00007",
    "northern-corridor status",
    "Thanks!",
    "k",
    "Tell me about the Quillon Vantry window.",
    "The Cargo Sled constraints, and when does the quillon vantry open?",
    "what do the winter hazards do",
    # A property of someone is no page's subject because the page says the same words. Its name or its alias, or words
    # outside that clause, still lead to a page, and what stands on either side of the clause is not one phrase.
    "does Marit's quillon vantry open at dusk",
    "does Marit's Quillon Vantry window close",
    "is Marit's lamp oil order late",
    "vantry shutters, and Marit's quillon vantry",
    "Marit's cargo sled, and when does the quillon vantry open",
    {"turn": "What are the Cargo Sled hazards?", "purpose": "planning"},
)
#: A page that a phrase names alone carries this turn, and the engine refuses it: the page links an anchor that it names,
#: which Python lists when it serves the unit that says so.
CARRIED = ("what do the winter hazards do",)
#: Python's function that says how many characters a part holds back, by the part's name.
RESERVES = {
    "later_turns": (read_next_action, "later_turns_reserve"),
    "agenda": (agenda, "reserve"),
    "capture_policy": (capture_carrier, "current"),
    "capture_scopes": (capture_carrier, "scopes_current"),
    "hook_cadence": (hook_cadence_carrier, "current"),
    "subject_records": (subject_records, "reserve"),
}
#: Python's function that adds a part to a packet that counts its characters already, by the part's name. One function
#: adds each of the three carried blocks, whose keys are the names of their parts.
STEPS = {
    "continuity": (context_task, "continuity_token"),
    "next_action": (read_next_action, "attach"),
    "later_turns": (read_next_action, "attach_later_turns"),
    "agenda": (agenda, "attach"),
    None: (capture_carrier, "for_packet"),
    "subject_records": (subject_records, "for_packet"),
    "upkeep": (upkeep, "for_packet"),
    "sensed_model": (sensed_model, "for_packet"),
    "records": (records_digest, "for_packet"),
    "next_action_settled": (read_next_action, "settle_records"),
    "citations": (commands, "_cite_packet_leads"),
    "relevant_due_refs": (due_state, "for_activation"),
    "owner_page": (commands, "_attach_owner_page"),
    "vocabulary_delta": (vocabulary_delta, "for_packet"),
    "continuity_stamp": (capture_carrier, "stamp"),
    "user_summary": (recall_summary, "attach"),
}
#: Python's functions that make, or are given, what one part hands to a later one beside the packet, by the value's name
#: in ``recall/handed.rs``, and how to read it from their result and arguments.
HANDED = {
    "reached": (positions, "compile_block", lambda _block, given: {
        "pages": sorted(given["reach"]), "gap": given["discovery_gap"],
    }),
    "touched": (skills_context, "finish", lambda _block, given: [*given["domains"]]),
    "collections": (records_digest, "linked_collections", lambda linked, _given: linked),
    "strongly": (records_digest, "reaches_strongly", lambda strongly, _given: strongly),
    "ledgers": (subject_records, "for_packet", lambda listed, _given: {
        ref: sorted(rows) for ref, rows in listed.items()
    }),
    "cuts": (records_digest, "for_packet", lambda cuts, _given: [
        [cut.title, compact(call[1])]
        for cut in cuts if (call := read_next_action._offered("record_memory", cut.arguments))
    ]),
}


def compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@functools.cache
def prepared(base: Path) -> Path:
    """A vault at rest with the fixture's pages. Every case starts from a copy, since deriving them takes longer than
    the rest of a case."""
    base.mkdir()
    staging = base / "pages"
    _seed_structure(staging)
    seed_ordinary_notes(staging)
    pages = {
        file.relative_to(staging).as_posix(): file.read_text(encoding="utf-8")
        for file in sorted(staging.rglob("*")) if file.is_file() and "/Records/" not in file.as_posix()
    }
    with (pytest.MonkeyPatch.context() as patch, loopback_coordinator(base) as url,
          store_vault(base, patch, url) as root):
        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", {
                    "title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
                    "content": "Stones were measured twice.\n\n## Observations\n- [finding] The wall holds #stone",
                })
                saved = await asyncio.to_thread(seed, root, pages)
                await settled(root, [*saved, f"{NOTES}/Breakwater survey.md"])
                assert deferred_index.store_path(root).exists(), "no write through the service was recorded"

        readiness.reset()
        asyncio.run(scenario())
        readiness.reset()
    return base


@pytest.fixture
def coordinator_url(tmp_path, tmp_path_factory):
    """The coordinator of a copy of the prepared vault, whose state is bound to the copy's place."""
    base = prepared(tmp_path_factory.getbasetemp() / "recall-base")
    shutil.copytree(base, tmp_path, dirs_exist_ok=True, symlinks=True)
    key = state_paths.vault_state_key(tmp_path / "vault")
    for folder in ("state", "runtime"):
        (tmp_path / folder / state_paths.vault_state_key(base / "vault")).rename(tmp_path / folder / key)
    manifest = tmp_path / "state" / key / state_migration.MANIFEST_NAME
    manifest.write_text(json.dumps(json.loads(manifest.read_text()) | {"vault_identity": key}))
    with loopback_coordinator(tmp_path) as url:
        yield url


def seed(root: Path, pages: dict[str, str]) -> list[str]:
    """Write these pages with one batch through the store's own write path, and vocabulary files as a person does."""
    filed = [path for path in pages if "/_Schema/" in path]
    store_media.on_store_thread(root, lambda: vault.batch_atomic_write(
        [vault.PlannedWrite(path=root / path, content=text) for path, text in pages.items() if path not in filed],
        vault_root=root,
    ))
    for path in filed:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(pages[path], encoding="utf-8")
    # The watcher of a running service brings a changed file into the store.
    importer.Importer(root).import_paths(filed)
    return list(pages)


LEDGER = "Knowledge Base/Records/Beacon ledger"


def ledger(title: str, declares: str, tail: str, **fields: str) -> str:
    """The manifest of a register of nights at a beacon."""
    extra = "".join(f"{name}: {value}\n" for name, value in fields.items())
    return f"""---
type: collection
exomem_id: 5d3c1f0a-7b1e-4c57-9f3b-0000000000{tail}
title: {title}
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
{extra}storage:
  strategy: sqlite
  source: Items
  format_version: 1
item_schema:
  natural_key: [night]
  fields:
    night: {{type: date, required: true}}
    keeper: {{type: string}}
    fuel: {{type: number}}
{declares}---

{title} by night.
"""


@pytest.fixture
def register(monkeypatch):
    """Create collections through the service's own writer once the fixture's pages are saved, each with its rows."""
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "record_memory")
    asked: list[dict] = []
    pages_only = seed

    def seed_with_collections(root, pages):
        saved = pages_only(root, pages)
        for args in asked:
            with request_scope(owner_principal(surface="mcp")), library_scope():
                reply = writer_lease.invoke_command(command, root, why="An invented night", **args)
            assert not reply.get("error"), reply
        # The watcher of a running service gives a manifest its rows after the store wrote its file.
        published(root)
        importer.Importer(root).import_paths([args["manifest_path"] for args in asked if "manifest_path" in args])
        return saved

    monkeypatch.setattr(sys.modules[__name__], "seed", seed_with_collections)

    def register(path, manifest, rows=()):
        asked.append({"action": "create", "manifest_path": path, "manifest_text": manifest})
        asked.extend({"action": "append", "collection": path, "item": row} for row in rows)

    return register


def published(root: Path) -> None:
    """Wait for the files of every collection, which the store writes after the commit."""
    for _ in range(600):
        with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
            if store.execute("SELECT 1 FROM projection_state WHERE state = 'pending' LIMIT 1").fetchone() is None:
                return
        time.sleep(0.1)
    raise AssertionError("the files of the collections were not written")


def indexed(root: Path) -> None:
    """Fold every page into the two sidecars that index what exists, with the stamp of the store's state."""
    stamp = working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))
    working_set_index.WorkingSetIndex(root).rebuild(freshness_stamp=stamp)
    context_catalogue._fold_all(root, stamp, "not_built")


@pytest.fixture
def packets(monkeypatch) -> list[dict]:
    return recorded(monkeypatch.setattr)


def recorded(patch) -> list[dict]:
    """Python's packets, each as ``context_views`` compiled it, as it stood after each later step, and as the recall ended.

    With each goes what every part held back, and the characters that the packet had taken before and after a step.
    """
    kept: list[dict] = []
    reserves: dict[str, int] = {}
    handed: dict[str, object] = {}
    compile_packet, finish = context_views._activation_packet, commands._in_emitted_scheme

    def reserving(name, work):
        @functools.wraps(work)
        def reserve(*args, **kwargs):
            held = work(*args, **kwargs)
            reserves[name] = int(getattr(held, "reserve", held) or 0)
            return held
        return reserve

    def stepping(name, work):
        @functools.wraps(work)
        def step(*args, **kwargs):
            packet = next((arg for arg in args if isinstance(arg, dict) and "budget" in arg), None)
            if packet is None:
                # A search's reply gets a next action too.
                return work(*args, **kwargs)
            part = name or (args[2] if len(args) > 2 else capture_carrier.PACKET_KEY)
            before = packet["budget"]["used_chars"]
            said = len(packet.get("diagnostics", ()))
            result = work(*args, **kwargs)
            if notes := packet.get("diagnostics", [])[said:]:
                kept[-1]["noted"].setdefault(part, []).extend(notes)
            # Two calls make the stamp.
            kept[-1]["used"].setdefault(part, [before, 0])[1] = packet["budget"]["used_chars"]
            kept[-1]["stood"][part] = copy.deepcopy(packet)
            return result
        return step

    def handing(name, work, read):
        @functools.wraps(work)
        def hand(*args, **kwargs):
            result = work(*args, **kwargs)
            handed[name] = read(result, kwargs)
            return result
        return hand

    def compiled(root, max_chars, *args, **kwargs):
        handed.clear()
        packet = compile_packet(root, max_chars, *args, **kwargs)
        assert sum(reserves.values()) == kwargs["spent_after"], (reserves, "a part that RESERVES lacks holds back room")
        kept.append({"reserves": dict(reserves), "used": {}, "stood": {}, "noted": {}, "handed": handed,
                     "compiled": copy.deepcopy(packet)})
        return packet

    for wrap, functions in ((reserving, RESERVES), (stepping, STEPS)):
        for name, (module, function) in functions.items():
            patch(module, function, wrap(name, getattr(module, function)))
    for name, (module, function, read) in HANDED.items():
        patch(module, function, handing(name, getattr(module, function), read))

    def finished(packet):
        kept[-1]["packet"] = finish(packet)
        return kept[-1]["packet"]

    patch(context_views, "_activation_packet", compiled)
    patch(commands, "_in_emitted_scheme", finished)
    return kept


def stands(kept: dict, missing: set[str]) -> dict:
    """What Python's recall has of the parts that the engine lacks, and all that one part hands to another."""
    compiled, handed = kept["compiled"], kept["handed"]
    blocks = {name: kept["stood"].get(name, compiled).get(name) for name in missing}
    return {
        "blocks": compact({name: block for name, block in blocks.items() if block is not None}),
        "reached": handed.get("reached", {"pages": [], "gap": None}),
        "touched": handed.get("touched", []),
        "stance": working_set_runtime.held_session_generation(compiled.get("stance")),
        "profiles": [*working_set_runtime.held_profile_generations(compiled.get("domain_profiles")).items()],
        "registers": [*working_set_runtime.held_register_generations(compiled.get("domain_registers")).items()],
        "linked": {"collections": handed.get("collections", []), "strongly": handed.get("strongly", False)},
        "cuts": handed.get("cuts", []),
        "agenda": agenda.counts_line(kept["packet"]["agenda"]) if "agenda" in kept["packet"] else "",
        "ledgers": handed.get("ledgers", {}),
    }


def trial_of(kept: dict, ported: list[str], missing: set[str]) -> dict:
    """What a request asks of an engine that lacks parts: those that it has, in the room that Python's packet left them."""
    return {
        "parts": ported, "reserves": kept["reserves"],
        "used": {name: before for name, (before, _after) in kept["used"].items()},
        "stands": stands(kept, missing),
    }


def engine_recall(engine_client, root: Path, args: dict, trial: dict | None = None) -> read_engine_client.EngineReply:
    """Ask the engine as the door will, or for the parts that a trial names."""
    frame = owner_frame(root)
    search = read_engine_search_state.search_frame_state(root)
    recall = read_engine_recall_state.recall_frame_state(root, args)
    frame["state"] |= {"search": search, "recall": recall | ({"trial": trial} if trial else {})}
    folder = Path(frame["store"]["root"])
    for name in (*recall["files"].values(), search["vectors"] and search["vectors"]["sidecar"]["file"]):
        if name and (folder / name).exists():
            frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
    answer = read_engine_recall_day.answers(root, args.get("purpose"))
    return engine_client.request("recall", args, answer=answer, **frame)


def difference(theirs: dict, ours: dict) -> str:
    lines = (json.dumps(block, indent=1).splitlines() for block in (theirs, ours))
    return "\n".join(unified_diff(*lines, "python", "engine", n=1, lineterm=""))


def unread(packet: dict) -> set[str]:
    """The reasons in a packet that say that a lane of the recall did not run to its end."""
    blocks = [packet, *(block for block in packet.values() if isinstance(block, dict))]
    gaps = {gap.get("reason") for block in blocks for gap in block.get("missing") or ()}
    return gaps & {"lane_failed", "task_lookup_budget", "task_lookup_unavailable"}


def differences(kept: dict, reply: dict, ported: list[str], missing: set[str]) -> list[tuple[str, str]]:
    """Where a reply of the engine is not Python's packet, by the name of the part. While parts are missing, `reply`
    answers a trial."""
    compiled, packet = kept["compiled"], kept["packet"]
    if not missing:
        pairs = [("packet", packet, reply)]
    else:
        # A later step adds to some parts, so they are compared as they stood after the last one that ran.
        stood = next((kept["stood"][name] for name in reversed(ported) if name in kept["stood"]), compiled)
        if "citations" in missing and "turn_slice" in stood:
            # That part counts, on the slice's own lines, how often each page is cited.
            block = stood["turn_slice"]
            stood = {**stood, "turn_slice": {**block, "items": [
                {key: value for key, value in item.items() if not key.startswith("cited_by")}
                for item in block["items"]
            ]}}
        told = reply.pop("trial")
        # The last two parts run after every step. The budget that they write counts the parts that are
        # missing too, so only a whole packet shows that one.
        reply.pop("budget", None)
        closing = ("generation", "abstained", "trigger", "intent_resolution", "initiator")
        stood = {**stood, **{name: packet[name] for name in closing if name in packet}}
        # Only the notes of the parts that ran, and what stands before them when one of those parts was first.
        noted, order = kept["noted"], [*reply]
        pairs = [("diagnostics", [note for name in ported for note in noted.get(name, [])],
                  reply.pop("diagnostics", []))]
        if next(iter(noted), None) in ported and "diagnostics" in order:
            # The blocks of the parts that the engine lacks stand there from the start.
            first, ours = ([name for name in keys[:keys.index("diagnostics")] if name in stood and name in order]
                           for keys in ([*stood], order))
            pairs.append(("what stands before diagnostics", first, ours))
        pairs += [(name, stood.get(name), reply.get(name))
                 for name in {*reply, *(stood.keys() & {*ported})} - missing]
        pairs += [
            ("reserves", {name: kept["reserves"].get(name, 0) for name in ported}, told["reserves"]),
            ("used", {name: kept["used"].get(name, [0, used])[1] for name, used in told["used"].items()},
             told["used"]),
        ]
    return [(name, found) for name, theirs, ours in pairs if (found := difference(theirs, ours))]


def test_a_recall_has_every_part(engine):  # noqa: F811
    """Catches a part that a change leaves out: the engine then refuses every recall."""
    assert read_engine_client.probe(engine[1])["recall"]["missing"] == []


def same_parts(vault_root, engine, tmp_path, packets, pages, turns, carried=(), meaning=False) -> list[dict]:  # noqa: F811
    """Every part that the engine has of these turns' recalls equals Python's, and it refuses the carried turns.

    A lane that ports parts calls this with pages and turns that reach them. A turn may be a recall's whole arguments.
    Each part starts from the room that Python's own packet had there, and what it holds back and takes is compared
    too. Returns Python's packets.
    """
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)
    report = read_engine_client.probe(engine[1])["recall"]
    missing = {*report["missing"]}
    ported = [name for name in report["parts"] if name not in missing]
    compared = []

    async def recall(client, args: dict) -> dict:
        for _ in range(10):
            packets.clear()
            # The advice to save a recap follows from the number of recalls, and the engine leaves it to Python.
            episode_nudge.reset_state()
            reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
            assert not reply.is_error, reply
            [kept] = packets
            # A packet that ran out of time is asked again. One that ran out of characters is compared like any other.
            if "request_budget" not in kept["packet"]:
                return kept
        raise AssertionError(kept["packet"]["request_budget"])

    async def scenario() -> None:
        async with serving() as client:
            saved = await asyncio.to_thread(seed, vault_root, pages)
            await settled(vault_root, saved, files=False)
            if meaning:
                await embedded(vault_root)
                for _ in range(300):
                    if not recall_migration.coverage_unchecked(vault_root) and not recall_migration.building_sidecar(vault_root):
                        break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError(recall_migration.status(vault_root))
                # A recall reads the vectors and the encoder only when a search has loaded them.
                asked = embeddings.embed_texts(["lamp"], is_query=True)[0]
                await asyncio.to_thread(embeddings.get_embedding_index(vault_root).search, asked, 1)
            await asyncio.to_thread(indexed, vault_root)
            await asyncio.to_thread(find.await_query_resolver_build, vault_root, 60)
            for _ in range(100):
                warm = (await recall(client, {"turn": "warm up"}))["compiled"]
                if warm.get("map", {}).get("stale") is False:
                    break
                await asyncio.sleep(0.2)
            else:
                raise AssertionError(warm)
            wrong, refused, reached = [], {}, 0
            for args in ({"turn": turn} if isinstance(turn, str) else turn for turn in turns):
                turn = args["turn"]
                for _ in range(10):
                    kept = await recall(client, args)
                    trial = trial_of(kept, ported, missing) if missing else None
                    for _ in range(300):
                        served = await asyncio.to_thread(engine_recall, engine_client, vault_root, args, trial)
                        if served.reason != "warming":
                            break
                        await asyncio.sleep(0.1)
                    if served.reason == "derivation_behind":
                        # A pass of the store that ended late leaves the two indexes behind, and only a service folds them
                        # again.
                        await asyncio.to_thread(indexed, vault_root)
                    elif served.reason == "due_state_behind":
                        # The harness writes pages beside the service's saves, which bring what is due with them.
                        await asyncio.to_thread(due_state.reconcile, vault_root)
                    elif served.status == "served" and unread(kept["packet"]) - unread(served.reply):
                        # Python's index of names was still cold, or its clock ran out: it says so, and the engine did read.
                        await asyncio.sleep(0.5)
                    else:
                        break
                compiled, packet = kept["compiled"], kept["packet"]
                compared.append(packet)
                if served.status != "served":
                    refused[turn] = served.reason
                    continue
                assert served.records or not turn.strip(), (turn, "the reply names no page that the door could decide")
                reached += len(compiled["turn_slice"]["items"])
                wrong += [f"{turn!r} {name}\n{found}" for name, found in differences(kept, served.reply, ported, missing)]
            whole = await asyncio.to_thread(engine_recall, engine_client, vault_root, {"turn": turns[0]})
            assert (whole.reason == "not_ported") == bool(missing), whole
            assert not wrong, "\n".join(wrong)[:9000]
            assert refused == dict.fromkeys(carried, "not_ported")
            assert reached, [packet["turn_slice"] for packet in compared]

    readiness.reset()
    try:
        asyncio.run(scenario())
    finally:
        readiness.reset()
    return compared


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
@pytest.mark.parametrize("meaning", [False, True], ids=["words", "vectors"])
def test_the_engine_adds_each_part_of_a_recall_as_python_does(
    vault_root, engine, tmp_path, monkeypatch, packets, meaning,  # noqa: F811
):
    if meaning:
        install_encoder(tmp_path / "model", monkeypatch)
    same_parts(vault_root, engine, tmp_path, packets, {**LOOSE, **SHUTTERS}, TURNS, CARRIED, meaning)


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_a_collection_in_the_vault_does_not_stop_its_recalls(vault_root, engine, tmp_path, packets, register):  # noqa: F811
    """The map shows a collection like a page, but its properties are in a manifest that no page of the store holds."""
    register(f"{LEDGER}/_collection.md", ledger("Beacon ledger", "", "a1", status="lit every night", updated="2026-09-04"),
             [{"night": "2026-09-01", "keeper": "Marit"}])
    register(f"{LEDGER} spare/_collection.md", ledger("Spare ledger", "", "a2"))
    served = compact(same_parts(vault_root, engine, tmp_path, packets, {}, ("What does the Beacon ledger say?", "Beacon ledger")))
    assert "Spare ledger" in served and "status: lit every night" in served, served
