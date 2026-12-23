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
import sys
from difflib import unified_diff
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from _public_call import public_call  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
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
    find,
    hook_cadence_carrier,
    positions,
    read_engine_client,
    read_engine_recall_state,
    read_engine_search_state,
    read_next_action,
    readiness,
    recall_summary,
    records_digest,
    sensed_model,
    skills_context,
    subject_records,
    upkeep,
    vault,
    vocabulary_delta,
    working_set_index,
    working_set_runtime,
)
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
)
#: A page carries these turns. Which other material it brings along is the task context's work, so the engine refuses.
CARRIED = ("when does the quillon vantry open", "ordinary note 00007")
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


def seed(root: Path, staging: Path, pages: dict[str, str]) -> list[str]:
    """Write the fixture's pages and these with one batch through the store's own write path."""
    staging.mkdir()
    _seed_structure(staging)
    seed_ordinary_notes(staging)
    texts = {
        file.relative_to(staging).as_posix(): file.read_text(encoding="utf-8")
        for file in sorted(staging.rglob("*")) if file.is_file() and "/Records/" not in file.as_posix()
    } | pages
    store_media.on_store_thread(root, lambda: vault.batch_atomic_write(
        [vault.PlannedWrite(path=root / path, content=text) for path, text in texts.items()], vault_root=root
    ))
    return list(texts)


def indexed(root: Path) -> None:
    """Fold every page into the two sidecars that index what exists, with the stamp of the store's state."""
    stamp = working_set_runtime._key_text(find.FreshnessSnapshot(root).projection_key("kb"))
    working_set_index.WorkingSetIndex(root).rebuild(freshness_stamp=stamp)
    context_catalogue._fold_all(root, stamp, "not_built")


@pytest.fixture
def packets(monkeypatch) -> list[dict]:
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
            result = work(*args, **kwargs)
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
        kept.append({"reserves": dict(reserves), "used": {}, "stood": {}, "handed": handed,
                     "compiled": copy.deepcopy(packet)})
        return packet

    for wrap, functions in ((reserving, RESERVES), (stepping, STEPS)):
        for name, (module, function) in functions.items():
            monkeypatch.setattr(module, function, wrap(name, getattr(module, function)))
    for name, (module, function, read) in HANDED.items():
        monkeypatch.setattr(module, function, handing(name, getattr(module, function), read))

    def finished(packet):
        kept[-1]["packet"] = finish(packet)
        return kept[-1]["packet"]

    monkeypatch.setattr(context_views, "_activation_packet", compiled)
    monkeypatch.setattr(commands, "_in_emitted_scheme", finished)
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
    return engine_client.request("recall", args, **frame)


def difference(theirs: dict, ours: dict) -> str:
    lines = (json.dumps(block, indent=1).splitlines() for block in (theirs, ours))
    return "\n".join(unified_diff(*lines, "python", "engine", n=1, lineterm=""))


def test_a_recall_has_every_part(engine):  # noqa: F811
    """Names the parts that a recall still lacks. The engine serves no recall before the last one is ported."""
    if missing := read_engine_client.probe(engine[1])["recall"]["missing"]:
        pytest.xfail(f"{len(missing)} parts are not ported: {', '.join(missing)}")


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
            reply = await client.call_tool(*public_call("recall_context", args), raise_on_error=False)
            assert not reply.is_error, reply
            [kept] = packets
            # A packet that ran out of time is asked again. One that ran out of characters is compared like any other.
            if "request_budget" not in kept["packet"]:
                return kept
        raise AssertionError(kept["packet"]["request_budget"])

    async def scenario() -> None:
        async with serving() as client:
            await call(client, "create_note", {
                "title": "Breakwater survey", "type": "insight", "unlinked_reason": "standalone",
                "content": "The stones were measured twice.\n\n## Observations\n- [finding] The wall holds #stone",
            })
            saved = await asyncio.to_thread(seed, vault_root, tmp_path / "staging", pages)
            await settled(vault_root, [*saved, f"{NOTES}/Breakwater survey.md"], files=False)
            assert deferred_index.store_path(vault_root).exists(), "no write through the service was recorded"
            if meaning:
                await embedded(vault_root)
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
                kept = await recall(client, args)
                compiled, packet = kept["compiled"], kept["packet"]
                compared.append(packet)
                keys = list(packet)
                assert keys == [key for key in report["places"] if key in packet], (turn, keys)
                trial = {
                    "parts": ported, "reserves": kept["reserves"],
                    "used": {name: before for name, (before, _after) in kept["used"].items()},
                    "stands": stands(kept, missing),
                } if missing else None
                for _ in range(300):
                    served = await asyncio.to_thread(engine_recall, engine_client, vault_root, args, trial)
                    if served.reason != "warming":
                        break
                    await asyncio.sleep(0.1)
                if served.status != "served":
                    refused[turn] = served.reason
                    continue
                assert served.records, (turn, "the reply names no page that the door could decide")
                reached += len(compiled["turn_slice"]["items"])
                if trial is None:
                    pairs = [("packet", packet, served.reply)]
                else:
                    # A later step adds to some parts, so they are compared as they stood after the last one that ran.
                    stood = next((kept["stood"][name] for name in reversed(ported) if name in kept["stood"]), compiled)
                    told = served.reply.pop("trial")
                    # The last two parts run after every step. The budget that they write counts the parts that are
                    # missing too, so only a whole packet shows that one.
                    served.reply.pop("budget", None)
                    closing = ("generation", "abstained", "initiator")
                    stood = {**stood, **{name: packet[name] for name in closing if name in packet}}
                    pairs = [(name, stood.get(name), served.reply.get(name))
                             for name in {*served.reply, *(stood.keys() & {*ported})} - missing]
                    pairs += [
                        ("reserves", {name: kept["reserves"].get(name, 0) for name in ported}, told["reserves"]),
                        ("used", {name: kept["used"].get(name, [0, used])[1] for name, used in told["used"].items()},
                         told["used"]),
                    ]
                for name, theirs, ours in pairs:
                    if found := difference(theirs, ours):
                        wrong.append(f"{turn!r} {name}\n{found}")
            whole = await asyncio.to_thread(engine_recall, engine_client, vault_root, {"turn": turns[0]})
            assert (whole.reason == "not_ported") == bool(missing), whole
            assert not wrong, "\n".join(wrong)[:9000]
            assert refused == dict.fromkeys(carried, "not_ported")
            assert reached, "no turn reached a page"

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
    same_parts(vault_root, engine, tmp_path, packets, LOOSE, TURNS, CARRIED, meaning)
