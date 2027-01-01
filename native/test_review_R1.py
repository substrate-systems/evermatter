"""Review R1, "what a turn is about": the engine's recall beside Python's where a turn points back, names two people
alike, or is read by a vault's own vocabulary.

``PYTHONPATH=tests pytest -p conftest native/test_review_R1.py`` runs it. ``EVERMATTER_R1_SECONDS``, ``EVERMATTER_R1_SEED``
and ``EVERMATTER_R1_LOG`` give the generator a longer run, other vaults, and a file for what it finds.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_read_page_parity import call  # noqa: E402
from test_recall_hunt import (  # noqa: E402
    BACK,
    FIRST_NOTE,
    ONE,
    PLAIN_STATUSES,
    REFUSED_DATES,
    Tally,
    Vault,
    built_engine,  # noqa: F401
    compared,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    hunt,
    packets,  # noqa: F401
    page,
    reached,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_parity import at_one_time, compiled_at, difference, indexed, seed  # noqa: E402
from test_search_parity import serving, settled  # noqa: E402

from evermatter import (  # noqa: E402
    context_catalogue,
    due_state,
    init,
    kbdir,
    read_engine_client,
    readiness,
    source_corrections,
    working_set_index,
)
from evermatter.collection_store import capability  # noqa: E402

pytestmark = pytest.mark.timeout(4000)

PRODUCTS = "Knowledge Base/Products"
PEOPLE = "Knowledge Base/Entities/People"


def thing(at: int, title: str, body: str = "It stands by the quay.") -> dict[str, str]:
    return {f"{PRODUCTS}/{title}.md": page(at, title, body, "note")}


def person(at: int, name: str) -> dict[str, str]:
    return {f"{PEOPLE}/{name}.md": page(at, name, "Works on the quay.", "entity").replace("status:", "entity_type: person\nstatus:", 1)}


@pytest.fixture
def both(engine, tmp_path, monkeypatch, packets, coordinator_url):  # noqa: F811
    """Ask both sides on one vault. A request may come with the settings of the server that serves it, which are set only
    once the vault is at rest. A function among the requests changes the vault between two of them."""

    def both(pages: dict[str, str], requests: list) -> list[tuple[dict, read_engine_client.EngineReply]]:
        monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
        with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
            monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
            engine_client = read_engine_client.ReadEngineClient(engine[1])
            engine_client.reopen_store(1)

            async def scenario() -> list[tuple[dict, read_engine_client.EngineReply]]:
                answers = []
                async with serving() as client:
                    await call(client, "create_note", FIRST_NOTE)
                    await asyncio.to_thread(seed, root, pages)
                    await settled(root, list(pages))
                    await asyncio.to_thread(due_state.reconcile, root)
                    await asyncio.to_thread(indexed, root)
                    for one in requests:
                        if callable(one):
                            await one(client, root)
                            continue
                        args, settings = one if isinstance(one, tuple) else (one, {})
                        with monkeypatch.context() as patch:
                            for name, value in settings.items():
                                patch.setenv(name, value)
                            for _ in range(3):
                                packet, served, _took = await compared(client, engine_client, root, packets, args)
                                assert packet is not None, args
                                if served.status != "served" or not difference(packet, at_one_time(packet, served.reply)):
                                    break
                            answers.append((packet, served))
                return answers

            readiness.reset()
            try:
                return asyncio.run(scenario())
            finally:
                readiness.reset()

    return both


def alike(packet: dict, served: read_engine_client.EngineReply) -> None:
    """The engine says what Python says. That it refuses is no difference, but then the test has compared nothing."""
    assert served.status == "served", served.reason
    assert not (found := difference(packet, at_one_time(packet, served.reply))), found


def alike_or_left_to_python(packet: dict, served: read_engine_client.EngineReply) -> None:
    if served.status == "served":
        alike(packet, served)


# ------------------------------------------------------------------------------------- what a setting or a copy changes


@ONE
def test_a_recall_that_is_switched_off_says_nothing(both):
    """The owner switched recall off on the server (`EVERMATTER_DISABLE_WORKING_SET`). Python answers that it is disabled and
    names no page. An engine that does not hear of it names the Tallow barge, and lists each other thing in its map."""
    [(packet, served)] = both(thing(1, "Tallow barge"), [({"turn": "Tallow barge"}, {"EVERMATTER_DISABLE_WORKING_SET": "1"})])
    assert packet["abstention"] == {"reason": "disabled"} and "Tallow" not in json.dumps(packet)
    alike_or_left_to_python(packet, served)


@ONE
def test_a_server_rolled_back_to_anchors_gets_anchors(both):
    """The owner rolled the packet back to its older form (`EVERMATTER_ACTIVATION_PACKET=anchors`). Python answers with the
    anchors and what is known of them. A map and a slice in their place are nothing that such a client reads."""
    [(packet, served)] = both(thing(1, "Tallow barge"), [({"turn": "Tallow barge"}, {"EVERMATTER_ACTIVATION_PACKET": "anchors"})])
    assert [anchor["title"] for anchor in packet["anchors"]] == ["Tallow barge"] and "map" not in packet
    alike_or_left_to_python(packet, served)


@ONE
def test_a_turn_slice_that_is_switched_off_is_not_served(both):
    """The owner switched the turn slice off (`EVERMATTER_ACTIVATION_TURN_SLICE=off`). Python serves the map alone. An
    engine that does not hear of it serves the slice, and leads that come from it."""
    [(packet, served)] = both(thing(1, "Tallow barge"), [({"turn": "Tallow barge"}, {"EVERMATTER_ACTIVATION_TURN_SLICE": "off"})])
    assert "map" in packet and "turn_slice" not in packet
    alike_or_left_to_python(packet, served)


@ONE
def test_profiles_that_are_switched_off_are_no_gap(both):
    """The owner switched the domain profiles off (`EVERMATTER_ACTIVATION_PROFILES=off`). Python says nothing of them. An
    engine that takes this for a failure tells the person that a part of memory could not be read this time."""
    [(packet, served)] = both(thing(1, "Tallow barge"), [({"turn": "Tallow barge"}, {"EVERMATTER_ACTIVATION_PROFILES": "off"})])
    assert "limits" not in packet and "could not" not in packet["user_summary"]
    alike_or_left_to_python(packet, served)


@ONE
def test_an_index_put_back_from_a_copy_shows_the_page_saved_after_it(both):
    """The state folder is put back from a copy while the engine runs, as a restore of a backup does, and then Ivory oil is
    saved. The index counts on from the copy and comes to a number that the engine has seen before. An engine that goes by the
    number alone answers from the rows that it kept: Ivory oil, which is there, is not in the reply, and nothing says so."""

    def sidecars(root) -> list[Path]:
        return [Path(working_set_index.sidecar_path(root)), Path(context_catalogue.sidecar_path(root))]

    async def kept(_client, root) -> None:
        for path in sidecars(root):
            with closing(sqlite3.connect(path)) as live, closing(sqlite3.connect(f"{path}.kept")) as copy:
                live.backup(copy)

    async def put_back(_client, root) -> None:
        for path in sidecars(root):
            with closing(sqlite3.connect(f"{path}.kept")) as copy, closing(sqlite3.connect(path)) as live:
                copy.backup(live)

    def saved(pages: dict[str, str]):
        async def save(_client, root) -> None:
            await asyncio.to_thread(seed, root, pages)
            await settled(root, list(pages))
            await asyncio.to_thread(indexed, root)

        return save

    turn = {"turn": "Sable oil, Ivory oil"}
    (before, first), (after, second) = both(
        thing(1, "Tallow barge"), [kept, saved(thing(3, "Sable oil")), turn, put_back, saved(thing(4, "Ivory oil")), turn])
    alike(before, first)
    assert "Ivory oil" in [title for title, _match in reached(after)]
    alike_or_left_to_python(after, second)


@ONE
def test_an_accent_on_a_sharp_s_is_read_alike(both):
    """A page whose title has an accent on a sharp s (an odd spelling, yet a possible one) is asked for by that title. Python is
    unsure of it: it joins the accent with the second "s" of the folded word once it cuts the text into words. An engine that
    keeps the two apart names the page as certain."""
    title = "Ma\u00df\u0301 kiln"
    [(packet, served)] = both(thing(1, title) | thing(2, "Copper gauge"), [{"turn": title}])
    alike_or_left_to_python(packet, served)


# ------------------------------------------------------------------------- what holds today, and no other test would miss


def heard(turn: str, *messages: str, role: str = "user", **more) -> dict:
    """A turn with the messages before it, the newest last."""
    return {"turn": turn, "conversation": {"recent": [{"role": role, "text": text} for text in messages], **more}}


QUAY = {
    **thing(1, "Tallow barge"), **thing(2, "Copper gauge"), **thing(3, "Harbour crane"), **thing(4, "Winch rope"),
    **thing(5, "Kelp ledger"), **thing(6, "Lantern mast"), **thing(7, "Sable anchor"), **thing(8, "Ivory rudder"),
    **thing(9, "Dusk buoy"), **thing(10, "Quill tiller"),
    **person(21, "Orrin Vale"), **person(22, "Orrin Marsh"), **person(23, "Mabel Reed"),
}
EVERY = "Tallow barge, Copper gauge, Harbour crane, Winch rope, Kelp ledger, Lantern mast, Sable anchor, Ivory rudder, Dusk buoy"


@ONE
def test_a_short_turn_means_what_was_said_before_it_and_only_then(both):
    """What "it", "she" or "them" stands for: nothing where the turn asks for the hour, closes the talk or brings its own
    list; one thing where one was named by the person; a choice where several were."""
    expected = [
        (heard("Is it 17 already?", "Tallow barge"), []),
        (heard("Leave it there", "Tallow barge"), []),
        (heard("Update it", "Tallow barge"), [("Tallow barge", "partial")]),
        (heard("Update it", "Tallow barge", role="assistant"), []),
        (heard("Update them", "Tallow barge and Copper gauge"), [("Tallow barge", "ambiguous"), ("Copper gauge", "ambiguous")]),
        (heard("Update them", EVERY), None),
        (heard("Pick one of these: a red one or a blue one", "Tallow barge"), []),
        (heard("Is Orrin late?", "Orrin Marsh"), None),
        (heard("Orrin", "Orrin Marsh"), None),
        (heard("Orrin Vale and Orrin Marsh", "Orrin Marsh"), None),
        ({"turn": "Is Orrin late?"}, [("Orrin Marsh", "ambiguous"), ("Orrin Vale", "ambiguous")]),
        ({"turn": "is orrin late?"}, None),
        (heard("Is Orrin late?", refs=[f"{PEOPLE}/Orrin Marsh.md"]), None),
        ({"turn": EVERY}, None),
        (heard("Update it", focus="status"), None),
    ]
    answers = both(QUAY, [args for args, _ in expected])
    for (args, said), (packet, served) in zip(expected, answers, strict=True):
        print(served.status, served.reason, json.dumps(args, ensure_ascii=False)[:130], reached(packet))
        if said is not None:
            assert sorted(reached(packet)) == sorted(said), args
        alike_or_left_to_python(packet, served)


CROWD = [f"{first} {second}" for first in ("Tallow", "Copper", "Lantern", "Sable") for second in ("Kelp", "Dusk", "Quill", "Buoy", "Mast", "Ibex", "Frost")]


@ONE
def test_a_long_list_of_choices_is_cut_at_the_same_place(both):
    """The message before named 28 things. A person who says "Update them" gets the choice of the same 24 from both sides."""
    pages = {name: text for at, title in enumerate(CROWD, 1) for name, text in thing(at, title).items()}
    asked = [
        heard("Update them", ", ".join(CROWD)),
        {"turn": "Update them", "max_chars": 12000, "conversation": {"recent": [{"role": "user", "text": ", ".join(CROWD)}]}},
        {"turn": ", ".join(CROWD), "max_chars": 12000},
    ]
    for packet, served in both(pages, asked):
        print(served.status, served.reason, packet["turn_slice"].get("overflow"), len(reached(packet)))
        alike_or_left_to_python(packet, served)


SHARED = {
    **thing(1, "Copper kiln (the old one)"), **thing(2, "Copper kiln (at the quay)"), **thing(3, "Winch rope (spare)"),
    **thing(4, "Harbour crane - north side"), **thing(5, "Harbour crane"), **thing(6, "Lantern mast (tall)"),
    **thing(7, "Sable Reed"), **thing(8, "Dusk buoy"), **thing(9, "Dusk buoy chain"),
    **person(21, "Mabel Reed"), **person(22, "Ivory Reed"), **person(23, "Orrin Vale"), **person(24, "Orrin Marsh"),
}


@ONE
def test_a_name_that_several_pages_can_have_is_not_settled_for_one(both):
    """Two kilns that differ only in the brackets, a crane whose short name is another crane, two people of one name, and a
    word that is a name only with a capital. A helper that asks by its focus alone gets a page only where one can be meant."""
    asked = [
        *({**heard("What is new?", focus=focus), "trigger": "task_refresh"} for focus in (
            "Copper kiln", "Winch rope", "Harbour crane", "Lantern mast", "it", "that one", "Reed", "Dusk buoy chain")),
        *({"turn": turn} for turn in (
            "Copper kiln", "Is the reed dry?", "Is Reed late?", "is reed late?", "REED", "cut some reed for Orrin", "Reed and orrin",
            "Ask Orrin about the reed", "Dusk buoy chain", "Dusk buoy chain and Dusk buoy", "The NASA ZQX report", "ZQX",
            "Lantern mast - it is tall", "it - Lantern mast", "Mabel - is she late?")),
    ]
    for args, (packet, served) in zip(asked, both(SHARED, asked), strict=True):
        print(served.status, served.reason, json.dumps(args), reached(packet))
        alike_or_left_to_python(packet, served)


@ONE
def test_a_source_that_is_replaced_between_two_turns_is_gone_from_the_next(both):
    """A person takes a report back while the engine runs. The map and the slice of the next turn may not name it, though the
    index and the catalogue did not move."""
    name = "Knowledge Base/_Sources/Research/Kelp soot trial.md"
    text = page(1, "Kelp soot trial", "Oil with kelp gave soot.", "source").replace("status:", "source_type: research\nstatus:", 1)
    identity = text.split("evermatter_id: ")[1].split("\n")[0]

    async def replaced(_client, root) -> None:
        receipt = source_corrections.receipt_root(root) / f"{identity}.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text("{}", encoding="utf-8")

    turn = {"turn": "Kelp soot trial of the Winch rope"}
    (before, first), (after, second) = both({name: text, **thing(2, "Winch rope")}, [turn, replaced, turn])
    print(first.status, first.reason, second.status, second.reason)
    assert first.status == "served" and "Kelp soot trial" in json.dumps(first.reply)
    alike(before, first)
    assert "soot trial" not in json.dumps(after["map"]) + json.dumps(after["turn_slice"])
    alike_or_left_to_python(after, second)


@ONE
def test_what_a_turn_brings_along_keeps_it_from_the_talk_before(both):
    """"Update it - Copper gauge" is about the gauge, and "Check this: `kelp glue`" about what it quotes, and not about the barge
    that was named before. Words that fill a turn do not change what it is about, and a dash keeps "lamp" and "wick" apart."""
    asked = [
        *(heard(turn, "Tallow barge") for turn in (
            "Update it - Copper gauge", "Copper gauge - update it", "Update it -- please", "- update it", "Is it done - and is she late?",
            "Check this: `kelp glue`", 'Fix this: "the wick is dry"', "Translate this: der Docht ist trocken", "Update these:\n- wick\n- soot",
            "ok so please update it", "yes, well, do it then", "ok", "and the other one?", "Now the second one please", "Same as before - go on",
            'Fix this: "it was"', "Update this: `x`", "Fix it: `a`", 'Explain this "and"', "Update it: barge", "Fix these: `the barge`")),
        *({**heard("What is new?", "Tallow barge", focus=focus), "trigger": "task_refresh"} for focus in (
            "Update it", "the previous one", "continue with that", "continue", "same as last time", "Copper gauge - update it")),
        {"turn": "Is the OX done?"}, {"turn": "is the ox done?"}, heard("Update it", "OX"), {"turn": "As usual, clean the Copper gauge"},
        {"turn": "clean the lamp wick"}, {"turn": "clean the lamp - wick is dry"}, {"turn": "clean the lamp -- wick is dry"},
        heard("Update it", "Orrin", "Tallow barge"), heard("Update it", "Tallow barge", "Orrin"),
        heard("Update it", "Tallow barge", "Copper gauge"), heard("Update it", "Tallow barge", "Is it late?"), heard("Update it", "Is she late?", "Mabel Reed"),
        heard("Update it", "Dusk buoy chain", "Tallow barge"), {"turn": "Dusk buoy chain, and Mabel Reed's kiln"},
    ]
    pages = QUAY | thing(11, "Dusk buoy chain") | thing(12, "OX panel") | thing(13, "Lampwick tin")
    for args, (packet, served) in zip(asked, both(pages, asked), strict=True):
        print(served.status, served.reason, json.dumps(args), reached(packet))
        alike_or_left_to_python(packet, served)


def dated(at: int, title: str, updated: str, body: str = "It stands by the quay.", folder: str = PRODUCTS) -> dict[str, str]:
    [(name, text)] = thing(at, title, body).items()
    lines = [f"updated: \"{updated}\"" if line.startswith("updated:") else line for line in text.split("\n")]
    if not any(line.startswith("updated:") for line in lines):
        lines.insert(1, f"updated: \"{updated}\"")
    return {name.replace(PRODUCTS, folder): "\n".join(lines)}


@ONE
def test_the_newest_comes_first_by_the_instant_and_not_by_the_clock_on_the_wall(both):
    """Six things changed within a day, each written with the clock of its own place, and two notes on one thing carry the
    same date. The map lists them in one order, the same note tells the state, and no budget cuts the list elsewhere."""
    notes = "Knowledge Base/Notes/Insights"
    pages = {
        **dated(1, "Tallow barge", "2026-03-01T00:30:00+05:30"), **dated(2, "Copper gauge", "2026-02-28T20:00:00Z"),
        **dated(3, "Harbour crane", "2026-02-28T14:10:00-05:00"), **dated(4, "Winch rope", "2026-02-28T19:05:00Z"),
        **dated(5, "Kelp ledger", "2026-02-28"), **dated(6, "Lantern mast", "2026-03-01"),
        **dated(7, "Sable oil", "2026-03-04", "Oil for the [[Tallow barge]].", notes),
        **dated(8, "Ivory oil", "2026-03-04", "Oil for the [[Tallow barge]].", notes),
    }
    every = "Tallow barge, Copper gauge, Harbour crane, Winch rope, Kelp ledger, Lantern mast"
    # A thing without a status of its own tells the newest note on it.
    pages = {name: text if notes in name else text.replace("status: active\n", "") for name, text in pages.items()}
    asked = [{"turn": every}, *(compiled_at(every, most) for most in range(1240, 2240, 40))]
    shown = set()
    for args, (packet, served) in zip(asked, both(pages, asked), strict=True):
        shown.add(len(reached(packet)))
        assert "max_chars" in args or "latest active note: Ivory oil" in json.dumps(packet["turn_slice"])
        alike(packet, served)
    print(sorted(shown))
    assert len(shown) > 1, "no budget cut the list"


@ONE
def test_the_map_names_a_talk_by_its_newest_recap(both):
    """One talk was put down three times, and the newest recap was not saved last. The map shows the talk once, by the newest:
    an older one says that the lens is still on order."""
    pages = thing(1, "Winch rope")
    for hour, title in ((2, "Lens quotes"), (3, "Lens fitted"), (1, "Lens order")):
        name = f"Knowledge Base/Sources/Episodes/2026-03-02-lens-ep0123456789ab-20260302t{hour:02d}0000000000-{hour:08x}.md"
        pages[name] = page(20 + hour, title, "The lens of the mast.", "source").replace(
            "status:", f"source_type: episode\ncaptured: 2026-03-02T{hour:02d}:00:00Z\nclient: codex\n"
            "episode: ep-0123456789ab0123456789ab01234567\nstatus:", 1)
    [(packet, served)] = both(pages, [{"turn": "Winch rope"}])
    assert [item["title"] for item in packet["map"]["items"] if item["kind"] == "thread"] == ["Lens fitted"]
    alike(packet, served)


@ONE
def test_a_page_whose_text_fits_better_does_not_settle_which_one_is_meant(both):
    """Two kilns, and the text of one of them speaks of peat. Both are a choice for "the kiln", and neither is named as sure."""
    pages = thing(1, "Sable kiln", "The kiln burns peat in winter, and the peat is dry.")
    pages |= thing(2, "Kiln door", "The door is painted in winter.") | thing(3, "Harbour crane", "Winter work.")
    [(packet, served)] = both(pages, [{"turn": "Does the kiln burn dry peat in winter?"}])
    assert sorted(reached(packet)) == [("Kiln door", "ambiguous"), ("Sable kiln", "ambiguous")]
    alike(packet, served)


# --------------------------------------------------------------------------------------------------- the generator

GIVEN = ("Orrin", "Mabel", "Dov", "Zoë", "Ivory", "Sable", "Quill")
FAMILY = ("Vale", "Marsh", "Quint", "Reed", "Tallow", "Ash-Holm", "O'Dell")
THINGS = ("Tallow", "Copper", "Harbour", "Lantern", "Winch", "Kelp", "Õlilamp", "Straße")
SORTS = ("barge", "gauge", "crane", "rope", "ledger", "berries", "status", "plan", "kiln's", "class")
#: What stands behind a name in a title. The index may give such a page the name before it as well.
QUALIFIERS = ("", "", "", "", " (the old one)", " — north pier", " - 2026", " (Copper)", ": a survey")
ASKING = ("{}", "{}?", "Is {} late?", "Tell me about {}", "{} and {}", "{} or {}?", "What does {} need for {}", "my {} and {}",
          "{}'s {}", "Update {} please", "the {}", "that {}", "Who is {}", "{}, not {}", "“{}” and {}", "- {}\n- {}",
          "How far is {} with the {}?", "ich plane {}", "remind me about {} — {}", "what about {}", "does {} say `{}`")
#: Turns that say what they mean only with what was said before.
POINTING = (*BACK, "Is she coming?", "Ask him about it", "What did they say?", "its rope", "Ship it", "Finish that one",
            "What about her?", "Update the barge", "and the crane?", "Close that project", "Those two", "How far is it?",
            "Is it cold there?", "Tell them it is done", "I have a new one", "Pick one: rope or crane", "Who owns it?",
            "Has he replied yet?", "the former", "What is it called?", "Move it to Friday", "Is that it?", "that's it, thanks")
KIN = ("mother", "brother", "ema", "Sister", "wife", "mother-in-law", "colleague")
VOCABULARIES = {
    "activation-conventions.yaml": "schema_version: 1\nstopwords: {add: [harbour]}\nowner_markers: {add: [our]}\n"
        "resolution: {rare_term_max_anchors: 1}\nreferential: {add_cues: [as usual, jätka], add_filler: [palun]}\n",
    "relationship-roles.yaml": "schema_version: 1\nentries:\n  mother-in-law:\n    label: Mother in law\n    aliases: [ämm, ämma]\n",
    "context-roles.yaml": "schema_version: 1\nroles:\n  active_plans:\n    evidence_cues: [ich plane]\n    evidence_categories: [decision]\n",
}


class Town(Vault):
    """A vault of people and things with names in common, and turns that lean on what was said before them."""

    def __init__(self, rng: random.Random, nested: bool) -> None:
        super().__init__(rng, nested)
        self.said: list[str] = []
        if self.odd and rng.random() < 0.8:
            # One page without an id, or with a status that no registry knows, sends every request of its vault to Python.
            self.odd = self.wild = False
            self.statuses = [status for status in self.statuses if status in PLAIN_STATUSES]
            self.dates = [date for date in self.dates if date not in REFUSED_DATES]

    def name(self) -> str:
        rng = self.rng
        if self.names and rng.random() < 0.08:
            return rng.choice(self.names)
        first, second = (GIVEN, FAMILY) if rng.random() < 0.45 else (THINGS, SORTS)
        name = f"{rng.choice(first)} {rng.choice(second)}{rng.choice(QUALIFIERS)}"
        self.names.append(name)
        return name

    def page(self) -> tuple[str, str]:
        path, text = super().page()
        if "/People/" in path and "relationship:" not in text and self.rng.random() < 0.5:
            text = text.replace("entity_type: person", f"entity_type: person\nrelationship: {self.rng.choice(KIN)}", 1)
        return path, text

    def records(self) -> list[dict]:
        # The store accepts a collection whose folder has a colon in its name and never writes its files.
        paths = {"manifest_path", "collection"}
        return [{name: value.replace(":", "") if name in paths else value for name, value in one.items()}
                for one in super().records()]

    def schema(self) -> dict[str, str]:
        files = super().schema()
        for name, text in VOCABULARIES.items():
            if self.rng.random() < 0.3:
                files[f"{self.base}_Schema/{name}"] = text
        return files

    def thing(self) -> str:
        rng = self.rng
        name = rng.choice(self.names) if self.names else "Lamp"
        bare = name.split(" (")[0].split(" — ")[0]
        parts = bare.split()
        return rng.choice((name, bare, bare.lower(), bare.upper(), parts[0], parts[-1], parts[0].lower(), f"{parts[0]}'s",
                           f"{parts[-1]}s", " ".join(reversed(parts)), "-".join(parts), rng.choice(KIN), self.words(1, 2)))

    def turn(self) -> str:
        rng = self.rng
        if rng.random() < 0.3:
            said = rng.choice(POINTING)
        elif rng.random() < 0.15:
            said = super().turn()
        else:
            shape = rng.choice(ASKING)
            said = shape.format(*(self.thing() for _ in range(shape.count("{}"))))
        return said

    def request(self, last: dict | None) -> dict:
        rng = self.rng
        args = super().request(last)
        if args["turn"].strip() and self.said and rng.random() < 0.6:
            talk = args.setdefault("conversation", {})
            talk["recent"] = [{"role": rng.choice(("user", "user", "user", "assistant")), "text": said}
                              for said in rng.sample(self.said, min(len(self.said), rng.randint(1, 4)))]
            if rng.random() < 0.25:
                talk["focus"] = self.thing()
                if rng.random() < 0.5:
                    args["trigger"] = "task_refresh"
        self.said = [*self.said[-6:], args["turn"]] if args["turn"].strip() else self.said
        return args


@ONE
@pytest.mark.parametrize("nested", [True, False], ids=["nested", "root"])
def test_random_towns_and_talks(engine, tmp_path, monkeypatch, packets, coordinator_url, nested):  # noqa: F811
    """Both sides say the same of every request of a random talk, while pages are saved, moved and deleted between them."""
    seconds = float(os.environ.get("EVERMATTER_R1_SECONDS", 18))
    seed = int(os.environ.get("EVERMATTER_R1_SEED", 7))
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    tally, until = Tally(), time.monotonic() + seconds
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        engine_client = read_engine_client.ReadEngineClient(engine[1])
        engine_client.reopen_store(1)

        async def scenario() -> None:
            async with serving() as client:
                await call(client, "create_note", FIRST_NOTE)
                town = Town(random.Random(seed), nested)
                await hunt(client, engine_client, root, packets, town, tally, until, rounds=8, turns=60)

        readiness.reset()
        try:
            asyncio.run(scenario())
        finally:
            readiness.reset()
            if log := os.environ.get("EVERMATTER_R1_LOG"):
                with open(log, "a", encoding="utf-8") as out:
                    out.write(json.dumps({"seed": seed, "nested": nested, "asked": tally.asked, "served": tally.served,
                                          "refused": tally.refused, "changed": tally.changed, "found": tally.found},
                                         ensure_ascii=False) + "\n")
    assert tally.served, tally.refused
    assert not tally.found, (tally.found[0]["args"], tally.found[0]["difference"])
