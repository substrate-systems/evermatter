"""The connector's recall reply fits the caller's `max_chars` (OpenSpec fit-recall-replies-to-their-size).

`max_chars` bounded only the packet's own material. The list of skills and collections, the saving policy, the rows
and the notices each had a bound of their own beside it, so a caller could not get a short reply. Every seam case
hands `bind_vault` the packet that an engine released, as the dispatcher does, so none depends on which engine
compiled it. `test_recall_reply_fits_real.py` holds the cases whose packet an engine compiled.
"""
from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NamedTuple

import pytest
from agent_surface import read_by_an_agent  # noqa: F401 - binds the surface for each test here
from fastmcp.tools.base import default_serializer
from test_capture_carrier import DURABLE_SENTENCE
from test_context_catalogue import _built, _page

from evermatter import (
    agenda,
    capabilities,
    capture_carrier,
    command_surface,
    commands,
    disk_report,
    domain_profiles,
    lexstore,
    prominence,
    read_door,
    read_next_action,
    recall_fit,
    recall_summary,
    release_notes,
    reply_judge,
    reporting_detail,
    served_context,
    serving_vault,
    standing_rules,
    working_set,
    working_set_runtime,
    write_intake,
    write_intake_notice,
    write_intake_recall,
    writer_lease,
)
from evermatter.governance import principal

TURN = "how do i price a commissioned vase for the spring fair"
SIZES = (1650, 2500, 6000, 8000)
SUFFIX = "(personal Evermatter)"
#: What the key `durable` adds to the shortest form of the saving policy. Whatever goes before it needs that much more.
DURABLE_ROOM = len(json.dumps({"durable": DURABLE_SENTENCE}))


def _skill(name: str, summary: str) -> dict[str, Any]:
    return {"kind": "skill", "name": name, "summary": summary, "ref": f"evermatter://memory/skill-{name}"}


def _token(**fields: Any) -> str:
    return working_set_runtime.encode_continuity(
        identity="i" * 16, roles_hash="r" * 16, conventions_hash="c" * 16, generation=7,
        refs=["evermatter://memory/kiln-log"], roles=[], thread="t" * 22, **fields,
    )


def _packet(**changes: Any) -> dict[str, Any]:
    """A released packet whose skills list, policy and map ride on every call beside what this turn reached."""
    collections = [
        {"kind": "collection", "name": f"Ledger {n:02}", "summary": f"One row for each delivery of clay batch {n}.",
         "ref": f"evermatter://memory/ledger-{n}"}
        for n in range(20)
    ]
    packet = {
        "positions": {"state": "ready", "about": "What the owner decided.", "items": [
            {"title": f"Studio rule {n}", "text": f"Deposit rule {n}: take half before the first firing.",
             "ref": f"evermatter://memory/position-{n}#unit", "date": "2026-02-01"} for n in range(4)
        ]},
        "standing_rules": {"state": "ready", "about": "Rules in force on these leads.", "items": [
            {"title": "Pricing rule", "text": "Quote a commission only after its glaze test.",
             "ref": "evermatter://memory/rule-1#unit"},
        ]},
        "agenda": {
            "available": True, "day": "Monday 2 March",
            "counts": {"today": 3, "waiting": 1, "agreed_undated": 2},
            "today": [{"title": f"Load kiln {n}", "in": "Studio plan", "state": "open", "starts": "2026-03-02"}
                      for n in range(3)],
            "agreed_undated": {"rows": [{"title": "Sort the glaze shelf"}], "more": 1, "move": "Raise these once."},
            "cut": {"rows": 1, "collections": ["Studio plan"]},
        },
        "stance": {"state": "ready", "generation": "stance-g", "items": [
            {"title": "Working style", "text": "Prefers one recommendation over a list. " * 3,
             "ref": "evermatter://memory/stance-1#unit"},
        ]},
        "task_context": {"state": "ready", "candidates": [
            {"title": f"Commission note {n}", "description": "What a commissioned piece took, by hours and clay. " * 3,
             "ref": f"evermatter://memory/commission-{n}", "read_ref": f"evermatter://memory/commission-{n}"}
            for n in range(6)
        ], "methods": {"items": []}},
        "turn_slice": {"state": "ready", "description": "Pages this message names.", "items": [
            {"title": "Spring fair", "match": "resolved", "description": "The stall, its dates and its fees.",
             "ref": "evermatter://memory/spring-fair"},
        ]},
        "records": {"about": "Rows of the collections this message reached.", "entries": [
            {"state": "ready", "truncated": False, "collection": {"title": "Vase sales", "ref": "evermatter://memory/sales"},
             "rows": [{"date": f"2026-01-{n + 1:02}", "piece": "vase", "price": 40 + n} for n in range(8)]},
        ], "omitted": 0},
        "map": {"state": "ready", "generation": "map-g", "description": "Topics in this memory.", "items": [
            {"title": f"Topic {n}", "description": "A hub page about one craft subject.",
             "ref": f"evermatter://memory/topic-{n}"} for n in range(25)
        ]},
        "skills": {"state": "ready", "generation": "skills-g", "advice": "Open a skill that covers the turn and follow it.",
                   "names_advice": "Open a named skill by search.",
                   "items": [_skill(f"kiln-check-{n:02}", f"Checks shelf {n} before a firing and logs the cones used.")
                             for n in range(40)] + collections,
                   "names": {"skill": [f"glaze-recipe-{n}" for n in range(12)]}, "omitted": 5},
        "capture_policy": prominence.capture_policy("silent", "advisory"),
        "continuity": _token(map_generation="map-g", skills_generation="skills-g", stance_generation="stance-g"),
        "generation": {"map_generation": "map-g"},
        "budget": {"limit_chars": 6000, "used_chars": 5200},
        "next_action": {"state": "skill_check", "tool": "read_page", "say": "The owner's own skills and collections are "
                        "listed in this recall. If one covers this turn, open it with read_page and follow it."},
        "abstained": False,
    }
    packet.update(changes)
    packet = {key: value for key, value in packet.items() if value is not None}
    recall_summary.attach(packet)
    return packet


def _small(**changes: Any) -> dict[str, Any]:
    """The packet of a small memory: a short list, no map and no rows, so that only the saving policy is long."""
    packet = _packet(**{"map": None, "records": None, "positions": None, "stance": None} | changes)
    packet["skills"] = {**packet["skills"], "items": packet["skills"]["items"][:3], "names": {}, "omitted": 0}
    recall_summary.attach(packet)
    return packet


@pytest.fixture
def reply_text(vault: Path, monkeypatch: pytest.MonkeyPatch):
    """The text that the connector's tool returns for a released packet, before the transport's reporting line."""
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    # A refusal names the vault that the process serves, which an earlier test of this process may have bound.
    monkeypatch.setattr(serving_vault, "_BOUND", [vault.resolve()])
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, vault, command=command)

    def call(released: dict[str, Any], compiles: Callable[[dict[str, Any]], object] | None = None,
             **arguments: Any) -> str:
        """`compiles` stands for the stages that hold back what the recall gives out once."""

        def dispatch(*args: Any, **kwargs: Any) -> dict[str, Any]:
            packet = copy.deepcopy(released)
            if compiles is not None:
                compiles(packet)
            return packet

        monkeypatch.setattr(writer_lease, "invoke_command", dispatch)
        with principal.request_scope(principal.owner_principal(surface="mcp")):
            return default_serializer(bound(**{"turn": TURN} | arguments))

    return call


def _line(vault: Path) -> int:
    """What the transport's reporting line adds after the tool returned."""
    probe = {"user_summary": "."}
    line = reporting_detail.with_guidance(probe, reporting_detail.CHOICES[reporting_detail.DEFAULT])
    return len(default_serializer(line)) - len(default_serializer(probe))


def _names(reply: dict[str, Any]) -> set[str]:
    return {item["name"] for item in (reply.get("skills") or {}).get("turn_items", ())}


@pytest.mark.parametrize("size", SIZES)
def test_a_reply_never_exceeds_the_size_that_the_caller_asked_for(vault: Path, reply_text, size: int) -> None:
    """The skills list alone was longer than the size asked for, so a short reply did not exist."""
    text = reply_text(_packet(), max_chars=size)

    assert len(text) + _line(vault) <= size
    reply = json.loads(text)
    assert "error" not in reply
    assert reply["user_summary"].endswith(SUFFIX)
    assert reply["limits"] and reply["next_action"]["say"]
    assert reply["store"] == serving_vault.block(vault)


@pytest.mark.parametrize("size", (1750, *SIZES[1:]))
def test_escaped_and_non_latin_text_is_measured_as_it_is_sent(vault: Path, reply_text, size: int) -> None:
    """A bound that counts a page's own characters misses the escapes that JSON adds to quotes, tabs and newlines."""
    body = 'Glasuur "tume"\t\\ kihid\n計画を確認 öö 🏺 ' * 5
    packet = _packet(
        task_context={"state": "ready", "candidates": [
            {"title": f"Märge {n}", "description": body, "ref": f"evermatter://memory/n-{n}"} for n in range(12)
        ], "methods": {"items": []}},
        standing_rules={"state": "ready", "items": [{"title": "Reegel", "text": body, "ref": "evermatter://memory/r#u"}]},
    )

    text = reply_text(packet, max_chars=size)

    assert len(text) + _line(vault) <= size
    assert "error" not in json.loads(text)


@pytest.mark.parametrize("size", (2500 + DURABLE_ROOM, 6000))
def test_a_number_is_measured_as_the_transport_writes_it(vault: Path, reply_text, size: int) -> None:
    """The transport writes the reply again when it adds its line, and spells some numbers longer than the tool did."""
    packet = _packet(positions=None, task_context=None, map=None, agenda=None)
    packet["records"]["entries"] = [
        {"state": "ready", "collection": {"title": f"Kiln {n}"}, "rows": [{"loss": [1e-7] * 12}]} for n in range(60)]
    line = reporting_detail.CHOICES[reporting_detail.DEFAULT]

    reply = json.loads(reply_text(packet, max_chars=size))

    assert reply["records"]["entries"]
    sent = json.dumps(reporting_detail.with_guidance(reply, line), ensure_ascii=False, separators=(",", ":"))
    assert len(sent) <= size


@pytest.mark.parametrize("size", (6000 + DURABLE_ROOM, 8000))
def test_the_skill_that_fits_the_turn_survives_the_general_list(vault: Path, reply_text, size: int) -> None:
    """A chat client learns of the owner's skills only here, so cutting the list whole hid the one skill it needed."""
    packet = _packet()
    packet["skills"]["items"].insert(33, _skill("Quote builder", "Prices a commissioned piece from hours, clay and firing."))

    reply = json.loads(reply_text(packet, max_chars=size))

    skills = reply["skills"]
    assert "Quote builder" in _names(reply)
    assert next(item for item in skills["turn_items"] if item["name"] == "Quote builder")["ref"]
    assert skills["advice"] == packet["skills"]["advice"]
    # The rest is a count and the calls that list or find it: 61 listed, 12 named and 5 only counted.
    assert "items" not in skills and "names" not in skills
    assert str(61 + 12 + 5 - len(_names(reply))) in skills["note"]
    assert "response_detail='full'" in skills["note"]
    assert reply["next_action"]["state"] == "skill_check"
    assert read_next_action.SKILLS_LISTED in packet["next_action"]["say"]
    longest = read_next_action.templates("activate_context", "read_page", "search_memory")["skill_check"]
    assert len(longest.replace(read_next_action.SKILLS_LISTED, recall_fit._SKILLS_SOME)) <= read_next_action.MAX_CHARS
    assert read_next_action.SKILLS_LISTED not in reply["next_action"]["say"] and "Only some" in reply["next_action"]["say"]
    assert reply["task_context"]["candidates"]


def test_the_step_to_the_skills_names_no_missing_ones_when_the_reply_holds_them_all(vault: Path, reply_text) -> None:
    packet = _small()
    fitting = [_skill(f"Vase price {n}", "Prices a commissioned vase for the spring fair.") for n in range(3)]
    packet["skills"] = {**packet["skills"], "items": fitting, "names": {}, "omitted": 0}
    whole = len(reply_text(copy.deepcopy(packet), max_chars=8000))
    seen = set()
    for size in range(2500, whole, 200):
        reply = json.loads(reply_text(copy.deepcopy(packet), max_chars=size))
        skills, move = reply.get("skills") or {}, reply["next_action"]
        if move.get("state") != "skill_check":
            continue
        listed = len(skills.get("turn_items") or skills.get("items") or ())
        assert ("Only some" in move["say"]) is (listed < 3) is ("not listed" in skills.get("note", "")), size
        seen.add(listed)
    assert 3 in seen


def _without_own_skills(packet: dict[str, Any]) -> dict[str, Any]:
    """The same packet for a memory whose skills and collections share no word with the turn."""
    skills = packet["skills"]
    listed = [{**item, "name": f"Shelf {n}", "summary": "Kiln shelf log. " * 4} for n, item in enumerate(skills["items"])]
    return {**packet, "skills": {**skills, "items": listed, "names": {}}}


def test_an_own_skill_takes_no_room_from_what_the_turn_reached(vault: Path, reply_text) -> None:
    """At a small size, one skill that shared a word with the turn cost the leads, the summary and the limits."""
    packet = _packet(agenda=None, records=None)
    packet["skills"]["items"].insert(3, _skill("Quote builder", "Prices a commissioned piece from hours, clay and firing."))
    recall_summary.attach(packet)
    short = 0
    for size in range(1250, 4001, 125):
        reply = json.loads(reply_text(packet, max_chars=size))
        plain = json.loads(reply_text(_without_own_skills(packet), max_chars=size))
        for name in ("task_context", "positions", "standing_rules", "turn_slice", "user_summary", "limits", "error"):
            assert reply.get(name) == plain.get(name), (size, name)
        if "error" not in reply:
            short += not _names(reply)
            assert any(name in reply for name in ("task_context", "positions", "standing_rules", "turn_slice")), size
    assert short


def test_a_rules_block_that_could_not_be_read_says_so_longer_than_the_map(vault: Path, reply_text) -> None:
    """Its text says that rules may exist that are not shown; an empty block has no use for that sentence."""
    unread = {"about": "When this block is unavailable, say that rules may exist. " * 8, "state": "unavailable",
              "supersession": "unchecked", "reason": "currency", "items": [], "overflow_refs": [], "omitted": 0}
    packet = _packet(standing_rules=unread)
    seen = set()
    for size in range(2000, 8001, 500):
        reply = json.loads(reply_text(packet, max_chars=size))
        block = reply.get("standing_rules")
        if block is None:
            assert "standing_rules" in reply["omitted"], size
            continue
        assert {**block, "about": unread["about"]} == unread, size
        seen.add(("about" in block, "map" in reply["omitted"]))
    assert {(True, True), (False, True)} <= seen and (False, False) not in seen, seen


def _found(reply: dict[str, Any]) -> int:
    return len((reply.get("task_context") or {}).get("candidates", ()))


def _fitting(vault: Path, reply_text, packet: dict[str, Any], sizes) -> dict[int, dict[str, Any]]:
    """The replies of the sizes that hold an answer. A smaller size gets one that is longer than it asked, and no size
    above one that fits does."""
    texts = {size: reply_text(packet, max_chars=size) for size in sizes}
    fitting = {size: text for size, text in texts.items()
               if max(len(text), recall_fit.text_chars(json.loads(text))) + _line(vault) <= size}
    assert fitting and all(size in fitting for size in texts if size >= min(fitting)), sorted(set(texts) - set(fitting))
    return {size: json.loads(text) for size, text in fitting.items()}


def _first_lead_needs(vault: Path, replies: dict[int, dict[str, Any]]) -> int:
    """The size of the shortest status with the first lead and nothing else that the turn reached."""
    smallest, whole = replies[min(replies)], replies[max(replies)]
    least = {name: value for name, value in smallest.items()
             if name not in ("task_context", "turn_slice", "standing_rules", "positions")}
    # The approaches yield before the first lead, so only a block that has none keeps its field for them.
    least["task_context"] = {name: value for name, value in whole["task_context"].items() if name != "methods" or not value["items"]}
    least["task_context"]["candidates"] = whole["task_context"]["candidates"][:1]
    if (smallest.get("standing_rules") or {}).get("items") and not _tells_of_rules(smallest):
        least["limits"] = [*smallest["limits"], recall_fit._LIMIT_RULES]
    least["omitted"] = sorted({*smallest["omitted"], "task_context", "turn_slice", "standing_rules", "positions"})
    return len(default_serializer(least)) + _line(vault)


def _rule(n: int, words: int = 1) -> dict[str, Any]:
    return {"title": f"Pricing rule {n}", "date": "2026-02-01", "text": "Quote a commission only after its glaze test. " * words,
            "ref": f"evermatter://memory/rule-{n}#unit"}


def _tells_of_rules(reply: dict[str, Any]) -> bool:
    return any("Rules in force may exist that this reply does not show" in line for line in reply.get("limits", ()))


@pytest.mark.parametrize("texts", ((1,), (15,), (4, 4, 4, 4)))
def test_a_rule_in_force_is_shown_or_the_reply_says_that_one_may_exist(vault: Path, reply_text, texts: tuple[int, ...]) -> None:
    """A small reply lost each rule and said only that more may be in memory, so the agent settled what was settled."""
    rules = [_rule(n, words) for n, words in enumerate(texts)]
    packet = _packet(records=None, stance=None, standing_rules={
        "about": standing_rules.ABOUT, "state": "ready", "supersession": "checked", "items": rules, "overflow_refs": [], "omitted": 0})
    replies = _fitting(vault, reply_text, packet, (*range(1000, 4001, 125), 5000, 6000, 7000, 8000))
    needs = _first_lead_needs(vault, replies)
    shown, held = set(), False
    for size, reply in replies.items():
        block = reply.get("standing_rules") or {"items": []}
        count = len(block["items"])
        assert [item["ref"] for item in block["items"]] == [rule["ref"] for rule in rules[:count]], size
        assert _tells_of_rules(reply) is (count < len(rules)), (size, count, reply.get("limits"))
        assert ("standing_rules" in reply.get("omitted", ())) is (count < len(rules)), size
        # The text on how to use a rule is one sentence or whole, and it is whole only beside every rule.
        assert not count or "settles the question" in block["about"], size
        assert not count or count == len(rules) or block["about"] != standing_rules.ABOUT, size
        assert _found(reply) or size < needs, (size, needs)
        assert (count and _found(reply)) or not held, (size, "a smaller reply held a rule and a lead")
        held = held or bool(count and _found(reply))
        shown.add((count, block.get("about") == standing_rules.ABOUT))
    assert {(0, False), (len(rules), False), (len(rules), True)} <= shown, shown


@pytest.mark.parametrize("supersession", ("checked", "unchecked"))
def test_the_short_text_on_rules_keeps_the_warning_about_later_changes(vault: Path, reply_text, supersession: str) -> None:
    """The sentence that replaces `about` left out that a later change may not be shown, though the field said unchecked."""
    packet = _packet(records=None, stance=None, standing_rules={
        "about": standing_rules.ABOUT, "state": "ready", "supersession": supersession, "items": [_rule(n, 4) for n in range(4)],
        "overflow_refs": [], "omitted": 0})
    texts = set()
    for size in range(1500, 4001, 125):
        block = json.loads(reply_text(packet, max_chars=size)).get("standing_rules") or {}
        if block.get("items"):
            texts.add(block["about"])
    short = texts - {standing_rules.ABOUT}
    assert short and all(("later change to a rule may not be shown" in text) is (supersession == "unchecked") for text in short), short


@pytest.mark.parametrize("state, items", (("unavailable", 0), ("partial", 1), ("empty", 0)))
@pytest.mark.parametrize("shape", ("wide", "small"))
def test_rules_that_were_not_all_read_are_told_and_checked_none_is_not(vault: Path, reply_text, state: str, items: int, shape: str) -> None:
    """`about` said that rules may exist that are not shown; without it, nothing did. A checked block has none to tell of."""
    block = {"about": standing_rules.ABOUT, "state": state, "supersession": "unchecked", "items": [_rule(n) for n in range(items)],
             "overflow_refs": [], "omitted": 0}
    packet = (_packet if shape == "wide" else _small)(standing_rules=block)
    told = set()
    for size in range(1000, 8001, 250):
        reply = json.loads(reply_text(packet, max_chars=size))
        if "error" in reply:
            continue
        whole = (reply.get("standing_rules") or {}).get("about") == standing_rules.ABOUT
        assert _tells_of_rules(reply) is (state != "empty" and not whole), (size, reply.get("limits"))
        told.add(_tells_of_rules(reply))
    assert told == ({True, False} if state != "empty" else {False})


@pytest.mark.parametrize("contract", (0, 60))
def test_the_first_lead_is_held_wherever_it_fits_beside_the_short_status(vault: Path, reply_text, contract: int) -> None:
    """A selected approach stood before the leads and counted as one, so a larger reply held none and still said to open one."""
    chosen = [{"title": "Pricing approach", "ref": "evermatter://memory/approach-1", "selection": "method_fit",
               "contract": "Weigh the clay before you quote. " * contract}] if contract else []
    packet = _packet(records=None, stance=None, task_context=_packet()["task_context"] | {"methods": {"items": chosen}})
    packet["next_action"] = read_next_action.move(packet)
    follow = "contract in the returned methods"
    assert (follow in packet["next_action"]["say"]) is bool(contract)
    replies = _fitting(vault, reply_text, packet, range(1000, 5501, 125))
    needs = _first_lead_needs(vault, replies)

    assert min(replies) < 1750 < needs + 500
    told = set()
    for size, reply in replies.items():
        assert _found(reply) or size < needs, (size, needs, reply["user_summary"])
        # The owner's approach follows the first lead and comes before the second.
        approach = (reply.get("task_context") or {}).get("methods", {}).get("items", ())
        assert bool(approach) or not contract or _found(reply) < 2, size
        assert follow not in reply["next_action"]["say"] or approach, size
        told.add((_found(reply) > 0, bool(approach)))
    assert not contract or {(True, False), (True, True)} <= told, told
    counts = [_found(reply) for reply in replies.values()]
    assert 0 not in counts[next(place for place, count in enumerate(counts) if count):], counts


def test_a_reply_without_a_lead_does_not_say_to_open_one(vault: Path, reply_text) -> None:
    """The summary told the agent to open a page that the reply did not name with a reference."""
    long = [{"title": "Commission note", "description": "By hours and clay. " * 60, "ref": "evermatter://memory/commission-1"}]
    packet = _packet(agenda=None, positions=None, records=None, turn_slice=None,
                     task_context={"state": "ready", "candidates": long, "methods": {"items": []}})
    assert "with read_page" in packet["user_summary"]

    without = 0
    for size in range(1250, 4001, 250):
        reply = json.loads(reply_text(packet, max_chars=size))
        if "error" in reply:
            continue
        assert "Memory found" in reply["user_summary"], size
        assert _found(reply) or "read_page" not in reply["user_summary"], (size, reply["user_summary"])
        without += not _found(reply)
    assert without


def test_the_engines_own_items_for_the_turn_come_first(vault: Path, reply_text) -> None:
    """The items that the engine picked for the turn went with the list that they stand beside."""
    packet = _packet()
    packet["skills"]["turn_items"] = [_skill("Fee table", "Rates for the studio's outside work.")]

    reply = json.loads(reply_text(packet, max_chars=6000 + DURABLE_ROOM))

    assert reply["skills"]["turn_items"][0]["name"] == "Fee table"


def test_a_fitting_skill_that_the_engine_could_only_name_is_still_named(vault: Path, reply_text) -> None:
    """An overflowing list gives some skills by name alone; one that fits the turn must not become part of a count."""
    packet = _packet()
    packet["skills"]["names"]["skill"].append("Commission pricing")

    reply = json.loads(reply_text(packet, max_chars=6000))

    assert {"kind": "skill", "name": "Commission pricing"} in reply["skills"]["turn_items"]
    assert reply["skills"]["names_advice"] == packet["skills"]["names_advice"]


def test_a_skill_or_collection_whose_page_the_turn_reached_is_its_own(vault: Path, reply_text) -> None:
    """A collection whose rows this reply holds shares no word with the turn, and is still about it."""
    packet = _packet()
    packet["skills"]["items"].append(
        {"kind": "collection", "name": "Stall book", "summary": "One row for each sale.", "ref": "evermatter://memory/sales"})

    assert "Stall book" in _names(json.loads(reply_text(packet, max_chars=6000)))


def test_what_the_turn_reached_outlives_what_rides_on_every_call(vault: Path, reply_text) -> None:
    """A short reply spent its room on the list, the map and the policy, and dropped the leads."""
    reply = json.loads(reply_text(_packet(), max_chars=2500))

    assert {"skills", "map", "stance", "capture_policy"} <= set(reply["omitted"])
    # What one more lead would not fit into goes back to the map, so a part of it may stay.
    assert "stance" not in reply and len((reply.get("map") or {}).get("items", ())) < len(_packet()["map"]["items"]) / 5
    assert reply["turn_slice"]["items"] and reply["standing_rules"]["items"] and reply["task_context"]["candidates"]


def test_the_default_size_holds_every_kind_of_thing_that_the_turn_reached(vault: Path, reply_text) -> None:
    reply = json.loads(reply_text(_packet()))

    assert len(reply["positions"]["items"]) == 4 and len(reply["task_context"]["candidates"]) == 6
    assert reply["records"]["entries"][0]["rows"] and reply["turn_slice"]["items"] and reply["standing_rules"]["items"]
    assert reply["agenda"]["today"], "the agenda keeps its rows while the turn's own material fits beside them"


def test_room_that_a_large_block_leaves_goes_back_to_the_blocks_cut_before_it(vault: Path, reply_text) -> None:
    """The policy is one large block, so cutting it left room unused while the preferences cut before it stayed out."""
    reply = json.loads(reply_text(_packet(map=None)))

    assert "capture_policy" in reply["omitted"]
    assert reply["stance"]["items"] and "stance" not in reply["omitted"]


def test_the_agenda_gives_up_its_rows_only_when_the_turn_would_get_nothing(vault: Path, reply_text) -> None:
    """The agenda's reserved share is most of a small reply, and its counts still tell the owner what the day holds."""
    packet = _packet()
    packet["agenda"]["today"] = [
        {"title": f"Load kiln {n} and note the shelf order", "in": "Studio plan", "state": "open"} for n in range(16)]
    packet["agenda"]["counts"]["today"] = 17
    del packet["capture_policy"]["durable"]  # It outlives the count of the follow-ups, and would take its room here.

    reply = json.loads(reply_text(packet, max_chars=2500))

    assert reply["turn_slice"]["items"]
    # The sixteen rows that left join the one that the agenda had already cut.
    assert reply["agenda"]["counts"]["today"] == 17 and reply["agenda"]["cut"]["rows"] == 17
    assert "today" not in reply["agenda"] and "agenda" in reply["omitted"]
    # The whole rule on raising agreed follow-ups went with their rows, so their count stays beside the short one.
    assert reply["agenda"]["counts"]["agreed_undated"] == 2
    assert reply["agenda"]["agreed_undated"] == {"more": 2, "move": agenda.MOVE_ALONE}


@pytest.mark.parametrize("size", SIZES)
def test_a_cut_reply_names_each_cut_block_and_says_so_in_words(vault: Path, reply_text, size: int) -> None:
    """A block that is absent without a word reads as memory that holds nothing."""
    packet = _packet()
    whole = recall_summary.project(copy.deepcopy(packet))

    reply = json.loads(reply_text(packet, max_chars=size))

    gone = {name for name in whole if name not in reply}
    assert "skills" in reply["omitted"] and gone <= set(reply["omitted"])
    assert "cut " in reply["user_summary"].lower()
    assert "may still be in memory" in " ".join(reply["limits"])


@pytest.mark.parametrize("size", SIZES)
def test_a_cut_reply_leaves_a_mark_for_each_page_that_it_no_longer_names(vault: Path, reply_text, size: int) -> None:
    """Without the marks the read door's shadow takes a page that only this cut left out for one that the engine shows
    too much. The engine can name the page of a line where this reply would have named the line."""
    packet = _packet()
    whole = recall_summary.project(copy.deepcopy(packet))
    marks: list[str] = []
    token = read_door._LEFT.set(marks)
    try:
        reply = json.loads(reply_text(packet, max_chars=size))
    finally:
        read_door._LEFT.reset(token)

    gone = reply_judge.only_named(whole, reply)
    assert gone
    pages = reply_judge.only_named({"ref": [name.partition("#")[0] for name in reply_judge.only_named(whole, {})]}, reply)
    assert {mark for mark in marks if mark.startswith(f"{read_door.CUT_OUT}:")} == {
        read_door.mark({"kind": read_door.CUT_OUT, "name": name}) for name in {*gone, *pages}}


def _policies(vault: Path, reply_text, disposition: str, sizes: range) -> dict[int, tuple[dict[str, Any], dict[str, Any]]]:
    """Each reply at these sizes with the saving policy that it holds."""
    packet = _small(capture_policy=prominence.capture_policy(disposition, "advisory"))
    replies = {size: json.loads(reply_text(packet, max_chars=size)) for size in sizes}
    return {size: (reply, reply["capture_policy"]) for size, reply in replies.items() if "error" not in reply}


@pytest.mark.parametrize("disposition", ("off", "advisory", "silent"))
def test_the_saving_policy_shortens_to_its_first_sentence_and_never_goes(vault: Path, reply_text, disposition: str) -> None:
    """The whole block or nothing: with no room for 3,000 characters a chat client was told nothing of what it may save.

    Each form but the shortest says where durable material is found."""
    whole = prominence.capture_policy(disposition, "advisory")
    held = _policies(vault, reply_text, disposition, range(1600, 8001, 400))
    forms = set()
    assert min(held) == 1600 and max(held) == 8000
    for size, (reply, policy) in held.items():
        assert policy["disposition"] == disposition and policy["say"].startswith(f"proactive_capture is {disposition}: ")
        assert ("capture_policy" in reply.get("omitted", ())) is (policy != whole), size
        # A lowered setting outranks what the agent holds elsewhere, so its shortest form says that too.
        assert disposition == "silent" or "outranks" in policy["say"]
        # The rest has a place, in words, and a block with nothing left out names none.
        assert ("response_detail='full'" in policy["say"]) is (policy != whole), size
        if "link_acceptance" in policy:
            assert policy["durable"] == DURABLE_SENTENCE, size
        assert DURABLE_SENTENCE not in policy["say"]
        forms.add(tuple(policy))
    assert held[8000][1] == whole
    if disposition != "off":
        assert {("disposition", "link_acceptance", "say", "durable"), tuple(whole)} <= forms
        assert tuple(whole) == ("disposition", "link_acceptance", "say", "durable", "rules")


@pytest.mark.parametrize("disposition", ("advisory", "silent"))
def test_the_shortest_saving_policy_says_where_durable_material_is_found_where_that_fits(
    vault: Path, reply_text, disposition: str,
) -> None:
    """The sentence was status, so a small reply that had no room for it was refused."""
    forms = set()
    for size, (reply, policy) in _policies(vault, reply_text, disposition, range(1600, 3001, 50)).items():
        if "link_acceptance" in policy:
            continue
        forms.add(tuple(policy))
        if "durable" in policy:
            assert policy["durable"] == DURABLE_SENTENCE, size
        else:
            assert len(json.dumps(reply, ensure_ascii=False, separators=(",", ":"))) + DURABLE_ROOM > size - _line(vault), size
            assert not any("durable" in limit for limit in reply["limits"]), size
    assert forms == {("disposition", "say"), ("disposition", "say", "durable")}


def test_no_saving_policy_that_is_off_says_where_durable_material_is_found(vault: Path, reply_text) -> None:
    held = _policies(vault, reply_text, "off", range(1600, 8001, 400))
    assert {tuple(policy) for _, policy in held.values()} == {("disposition", "say")}


@pytest.mark.parametrize("setting", ("off", "advisory", "confirm-shortcut"))
def test_the_shortest_policy_keeps_the_owners_setting_for_queued_relations(vault: Path, reply_text, setting: str) -> None:
    """"Save without asking" beside no word on relations reads as leave to accept them, and no tool refuses that."""
    packet = _small(capture_policy=prominence.capture_policy("silent", setting))

    held = json.loads(reply_text(packet, max_chars=1600))["capture_policy"]

    assert prominence.link_lead(setting) in held["say"] and "rules" not in held


def test_a_reply_that_shortened_only_the_policy_does_not_say_that_memory_was_left_out(vault: Path, reply_text) -> None:
    """The policy is no memory: told that the reply was cut, the agent would recall again and find nothing more."""
    packet = _small()

    reply = json.loads(reply_text(packet, max_chars=5000))

    assert reply["omitted"] == ["capture_policy"]
    assert reply["user_summary"] == packet["user_summary"] and reply.get("limits") == packet.get("limits")
    assert reply["next_action"] == packet["next_action"]


@pytest.mark.parametrize("name", ("records", "subject_records"))
@pytest.mark.parametrize("size", (2500, 8000))
def test_rows_that_were_cut_name_the_tool_that_finds_rows(vault: Path, reply_text, name: str, size: int) -> None:
    """A recall that lacked nothing else sent its reader to a page search, which never finds a row."""
    packet = _packet(records=None)
    entry = _packet()["records"]["entries"][0]
    packet[name] = {"about": "Rows.", "entries": [{**entry, "rows": entry["rows"] * 60}]}
    recall_summary.attach(packet)

    reply = json.loads(reply_text(packet, max_chars=size))

    assert name in reply["omitted"]
    assert any("query_records" in sentence and "search_memory finds no rows" in sentence for sentence in reply["limits"])


@pytest.mark.parametrize("sentence, kept", (
    (recall_summary._LIMIT_COLLECTIONS_REACHED.replace("<names>", "Vase sales and Clay deliveries"),
     ("Vase sales and Clay deliveries", "query_records")),
    (recall_summary._LIMIT_COLLECTIONS_UNAVAILABLE, ("could not be loaded", "query_records")),
    (recall_summary._LIMIT_INCOMPLETE_RECORDS, ("check query_records before saying what the person has",)),
    (recall_summary._LIMIT_INCOMPLETE_BEYOND_RECORDS.replace("<names>", "Vase sales"),
     ("check query_records before saying what the person has",)),
    (recall_summary._LIMIT_STALE, ("Recent changes may be missing",)),
))
def test_a_limit_that_the_reply_says_nowhere_else_keeps_its_meaning_at_any_size(
    vault: Path, reply_text, sentence: str, kept: tuple[str, ...],
) -> None:
    """The status of one sentence each kept it only when the fit itself had cut the rows, so the agent never asked. And it
    dropped that the leads can be older than the vault, with the marks that say so in full."""
    packet = _packet(records=None, agenda=None)
    packet["limits"] = [recall_summary._LIMIT_OUT_OF_TIME, sentence]
    short = 0
    for size in (1250, 1500, 2000, 2500, 6000):
        reply = json.loads(reply_text(packet, max_chars=size))
        if "error" in reply:
            continue
        short += packet["limits"][0] not in reply["limits"]
        said = [text for text in reply["limits"] if all(part in text for part in kept)]
        assert len(said) == 1, (size, reply["limits"])
    assert short, "no size reached the short status, so the case showed nothing"


@pytest.mark.parametrize("name", ("ambiguity", "anchors"))
def test_an_ambiguous_reply_says_where_its_choices_are(vault: Path, reply_text, name: str) -> None:
    """The summary said that next_action lists the choices, beside a next step that asked for a larger reply."""
    choices = [{"title": f"Spring fair {n}", "ref": f"evermatter://memory/fair-{n}"} for n in range(8)]
    packet = _packet(
        **{"turn_slice": None, "task_context": None, "positions": None, "records": None, "standing_rules": None,
           "agenda": None, name: choices},
        abstained=True, abstention={"reason": "ambiguous"},
        next_action={"state": "ambiguous", "tool": "recall_context", "say": "These candidates need a choice."})
    assert "next_action lists the choices" in packet["user_summary"]

    sizes, counted = 0, set()
    for size in (1000, 1250, 1500, 2500, 6000):
        reply = json.loads(reply_text(packet, max_chars=size))
        if "error" in reply:
            continue
        sizes += 1
        assert reply["omitted"] and reply[name], size
        said = "this reply lists the choices" if len(reply[name]) == len(choices) else "this reply lists some of the choices"
        assert "next_action" not in reply["user_summary"] and said in reply["user_summary"], size
        counted.add(len(reply[name]) == len(choices))
        # A larger reply holds the same choices, so the next step is to choose.
        assert "choice" in reply["next_action"]["say"] or "`anchor`" in reply["next_action"]["say"], size
    assert sizes > 2 and counted == {True, False}


def test_the_choices_of_an_ambiguous_message_outlive_the_preferences(vault: Path, reply_text) -> None:
    """The summary said that the next step lists the choices, and the reply had dropped them for a preference."""
    choices = [{"title": f"Spring fair {n}", "ref": f"evermatter://memory/fair-{n}"} for n in range(4)]

    reply = json.loads(reply_text(_packet(anchors=choices, turn_slice=None), max_chars=2500))

    assert reply["anchors"] and "stance" not in reply


def test_a_reply_that_cut_the_rows_does_not_say_it_holds_every_row(vault: Path, reply_text) -> None:
    packet = _packet(missing=[{"block": "map", "reason": "budget"}])
    packet["records"]["entries"][0]["rows"] *= 20
    assert "holds every row" in " ".join(packet["limits"])

    reply = json.loads(reply_text(packet, max_chars=2500))

    assert "records" in reply["omitted"]
    assert "holds every row" not in " ".join(reply["limits"])


def test_rows_shorten_to_their_first_and_the_entry_counts_what_is_left(vault: Path, reply_text) -> None:
    """A long list took its whole block with it, and part of a list that does not say so misleads."""
    packet = _packet()
    small = packet["records"]["entries"][0]
    large = copy.deepcopy(small)
    large["collection"] = {"title": "Clay deliveries", "ref": "evermatter://memory/clay"}
    large["rows"] *= 20
    packet["records"]["entries"].append(large)

    reply = json.loads(reply_text(packet, max_chars=working_set.LISTS_BUDGET_CHARS))

    # Both lists stay, each with its first rows, and each entry says so.
    for entry, whole in zip(reply["records"]["entries"], (small, large), strict=True):
        shown = len(entry["rows"])
        assert entry["collection"] == whole["collection"] and 2 <= shown < len(whole["rows"])
        assert entry["rows"] == whole["rows"][:shown] and entry["truncated"]
        assert entry["left_out"]["rows"] == len(whole["rows"]) - shown
        assert entry["summary"].startswith(f"Cut to fit: only the first {shown} of these rows are here.")
    assert "records" in reply["omitted"]


def test_a_recall_that_names_no_size_keeps_every_row_it_found(vault: Path, reply_text) -> None:
    """The connector passes no size on, so what answers the turn is not cut to the default."""
    packet = _packet()
    large = copy.deepcopy(packet["records"]["entries"][0])
    large["collection"] = {"title": "Clay deliveries", "ref": "evermatter://memory/clay"}
    large["rows"] *= 20
    packet["records"]["entries"].append(large)

    text = reply_text(packet)
    reply = json.loads(text)

    assert reply["records"]["entries"] == packet["records"]["entries"]
    assert working_set.LISTS_BUDGET_CHARS < len(text.encode()) <= working_set.MAX_BUDGET_CHARS


@pytest.mark.parametrize("state, name", (("skill_check", "skills"), ("task_read", "task_context"), ("review_due", "stance")))
def test_the_next_step_never_points_at_a_block_that_was_cut(vault: Path, reply_text, state: str, name: str) -> None:
    """The reply told the agent to open an item of a list that it no longer held."""
    packet = _packet(next_action={"state": state, "tool": "read_page", "say": f"Open an item of {name}."})
    for size in SIZES[1:]:
        reply = json.loads(reply_text(packet, max_chars=size))
        if reply["next_action"]["say"] == packet["next_action"]["say"]:
            assert any(reply[name].get(key) for key in ("items", "turn_items", "candidates")), size


def test_a_reset_survives_every_size(vault: Path, reply_text) -> None:
    """The order to discard what the agent holds is a restriction, so a short reply must not lose it."""
    packet = _packet(agenda=None, next_action={"state": "method_reset", "tool": "read_page",
                                  "say": "Discard the skills, collections and approaches you hold before reuse."})
    for size in SIZES:
        reply = json.loads(reply_text(packet, max_chars=size))
        assert "Discard" in reply["next_action"]["say"], size


def test_a_notice_added_after_the_projection_counts_in_the_size(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The notices went on after the packet was bounded, so they came on top of the size asked for."""
    notice = {"say": 'Evermatter Cloud restarts tonight; "saves" then wait a minute. ' * 4}
    monkeypatch.setattr(command_surface, "gateway_service_notice", lambda: notice)
    monkeypatch.setattr(disk_report, "warning", lambda root: "The disk is nearly full. " * 6)

    text = reply_text(_packet(), max_chars=2500)

    assert len(text) + _line(vault) <= 2500
    reply = json.loads(text)
    assert reply["service_notice"] == notice and reply["disk_warning"]


def test_a_fitted_recall_holds_its_save_notice(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    counts = write_intake_notice.Counts(failed=2, unconfirmed=0, full=True, past_window=2, gather_past=True)
    monkeypatch.setattr(write_intake_notice, "caller_counts", lambda root, who: counts)

    text = reply_text(_packet(), max_chars=2500)

    assert len(text) + _line(vault) <= 2500
    notice = json.loads(text)["save_notice"]
    assert notice.startswith("2 saves failed") and notice.endswith(write_intake_notice.FULL_LINE)


def test_an_update_notice_counts_as_told_only_when_the_reply_carries_it(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A notice recorded as told on a reply that had no room for it would never reach the person."""
    monkeypatch.setattr(release_notes, "running_version", lambda: "9.9.9")
    monkeypatch.setattr(release_notes, "releases", lambda: [SimpleNamespace(
        parsed=release_notes.parse_version("9.9.9"), notes=[SimpleNamespace(text="Short replies now fit. " * 8)])])
    monkeypatch.setattr(command_surface, "gateway_app_id", lambda: "app-one")
    release_notes._record(vault, "app-one", release_notes.parse_version("1.0.0"), "1.0.0")

    assert "error" not in json.loads(reply_text(_packet(), max_chars=500))
    assert "update_notice" not in json.loads(reply_text(_packet(), max_chars=1500))
    assert json.loads(reply_text(_packet(), max_chars=8000))["update_notice"]["version"] == "9.9.9"
    assert "update_notice" not in json.loads(reply_text(_packet(), max_chars=8000))


def test_a_status_that_does_not_fit_is_answered_at_a_size_that_holds_it(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Neither a refusal nor a reply that dropped its status: the size grows until both are there."""
    notice = {"say": "Evermatter Cloud restarts tonight for an upgrade. " * 12}
    monkeypatch.setattr(command_surface, "gateway_service_notice", lambda: notice)

    reply = json.loads(reply_text(
        _packet(), lambda packet: served_context.finalize(vault, packet), max_chars=500))

    assert "error" not in reply and reply["service_notice"] == notice
    assert reply["store"] == serving_vault.block(vault)
    assert reply["task_context"]["candidates"]


@pytest.mark.parametrize("size", (500, 2500, 6000, working_set.MAX_BUDGET_CHARS))
def test_a_recall_that_found_leads_and_had_room_for_none_says_so(vault: Path, reply_text, size: int) -> None:
    """The search has run, so no size is a reason to answer nothing: the reply says what it could not hold."""
    packet = _packet(
        positions=None, standing_rules=None, records=None, turn_slice=None, map=None, skills=None,
        task_context={"state": "partial", "candidates": [], "methods": {"items": []},
                      "missing": [{"role": "task_context", "reason": "budget"}]})

    reply = json.loads(reply_text(packet, max_chars=size))

    assert "error" not in reply and "More leads matched" in " ".join(reply["limits"])


def test_a_reply_that_fits_is_the_reply_of_today(vault: Path, reply_text) -> None:
    """The fit changes nothing for a small memory: the same fields, in the same order, byte for byte."""
    packet = _small(capture_policy=None)
    with principal.request_scope(principal.owner_principal(surface="mcp")), prominence.request_scope(vault):
        policy = capture_carrier.current(None, room=working_set.MAX_BUDGET_CHARS)

    text = reply_text(packet, continuity=working_set_runtime.with_capture_policy(_token(), policy.digest))

    today = recall_summary.project(copy.deepcopy(packet)) | {"store": serving_vault.block(vault)}
    assert text == default_serializer(today)
    # A caller that does not hold the policy gets it, although the engine left it out of the packet without a word.
    owed = json.loads(reply_text(packet, max_chars=8000))
    assert owed.pop("capture_policy") == policy.block
    assert working_set_runtime.decode_continuity(owed.pop("continuity"))["capture_policy"] == policy.digest
    assert owed == {key: value for key, value in today.items() if key != "continuity"}


def test_full_detail_is_the_whole_packet_at_any_size(vault: Path, reply_text) -> None:
    """A caller that asks for the whole packet by name gets it, and so do REST and the CLI, which skip this seam."""
    packet = _packet()

    text = reply_text(packet, max_chars=500, response_detail="full")

    today = recall_summary.project(copy.deepcopy(packet), "full") | {"store": serving_vault.block(vault)}
    assert text == default_serializer(today)


def test_a_cut_block_is_not_recorded_as_delivered(vault: Path, reply_text) -> None:
    """The token and the served row claimed a list and a map that the reply had cut, so no later reply sent them."""
    reply = json.loads(reply_text(_packet(), lambda packet: served_context.finalize(vault, packet)))

    assert {"map", "skills"} <= set(reply["omitted"])
    held = working_set_runtime.decode_continuity(reply["continuity"])
    assert held is not None and held["thread"] == "t" * 22
    assert "map_generation" not in held and "skills_generation" not in held
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        row = served_context.read(vault, served_context_id=reply["served_context_id"])["record"]
    assert row["map_generation"] is None and row["skills_generation"] is None
    assert len(row["task_context"]["candidates"]) == len(reply["task_context"]["candidates"])


def test_a_whole_block_stays_attested_beside_a_cut_one(vault: Path, reply_text) -> None:
    reply = json.loads(reply_text(_packet(map=None)))

    assert "stance" not in reply["omitted"]
    held = working_set_runtime.decode_continuity(reply["continuity"])
    assert held["stance_generation"] == "stance-g" and "skills_generation" not in held


@pytest.mark.parametrize("size, told", ((2000, False), (8000, True)))
def test_a_vocabulary_notice_is_told_only_when_the_reply_carries_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch, size: int, told: bool,
) -> None:
    """The notice comes once per change; recorded at release, a reply that cut it was the only one to hold it."""
    from evermatter import vocabulary_delta

    delivered: list[str] = []
    # Long enough that the room which a dropped lead leaves in a small reply does not hold it.
    block = {"entries": [{"registry": "relations", "key": f"studio.fires-{n}", "label": f"fires {n}"} for n in range(8)]}
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    monkeypatch.setattr(vocabulary_delta, "pending", lambda *args, **kwargs: SimpleNamespace(block=block))
    monkeypatch.setattr(vocabulary_delta, "deliver", lambda *args, **kwargs: delivered.append("told") or block)
    packet = _packet(map=None)
    if told:
        packet["skills"]["items"] = packet["skills"]["items"][:2]

    def release(command, root, **kwargs):
        released = copy.deepcopy(packet)
        vocabulary_delta.for_packet(root, released)
        assert released["vocabulary_delta"] == block
        return released

    monkeypatch.setattr(writer_lease, "invoke_command", release)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, vault, command=command)
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        reply = bound(turn=TURN, max_chars=size)

    assert ("vocabulary_delta" in reply) is told
    assert delivered == (["told"] if told else [])


def test_a_notice_that_comes_once_outlives_the_map(vault: Path, reply_text) -> None:
    """The map fills whatever room it gets, so in a large memory a notice behind it would never have arrived."""
    block = {"entries": [{"registry": "relations", "key": "studio.fires", "label": "fires"}]}

    reply = json.loads(reply_text(_packet(vocabulary_delta=block)))

    assert "map" in reply["omitted"] and reply["vocabulary_delta"] == block


@pytest.mark.parametrize("size, told", ((500, False), (1500, False), (8000, True)))
def test_a_request_to_record_that_was_cut_comes_again(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch, size: int, told: bool,
) -> None:
    """The request waits a while after it was sent; one that a reply left out never reached the agent."""
    from evermatter import capture_sweep, episode_nudge

    episode_nudge.reset_state()
    monkeypatch.setattr(capture_sweep, "_proactive_capture_permitted", lambda: True)
    monkeypatch.setattr(command_surface, "mcp_retry_scope", lambda: "principal:abc")
    monkeypatch.setattr(command_surface, "mcp_caller_identity", lambda: {
        "client_name": "chat", "client_version": "1", "transport": "http", "session_id": None})
    for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS - 1):
        assert episode_nudge.on_activation(vault) is None

    reply = json.loads(reply_text(
        _packet(map=None), lambda packet: commands._attach_episode_advice(vault, packet), max_chars=size))

    assert ("episode_due" in reply) is told
    assert (episode_nudge.before_activation(vault) is None) is told
    episode_nudge.reset_state()


@pytest.mark.parametrize("size, told", ((500, False), (1500, False), (8000, True)))
def test_advice_on_a_missed_name_that_was_cut_comes_again(vault: Path, reply_text, size: int, told: bool) -> None:
    """The advice waits a day after it was sent; one that a reply left out never reached the agent."""
    from evermatter import working_set_learning as learning

    page = "Knowledge Base/Notes/spring-fair.md"
    other = learning.record_miss(vault, page, "cue")
    learning.mark_advised(vault, other)
    missed = learning.record_miss(vault, page, "naming")
    advice = {"kind": "activation-learning", "target": {"ref": "evermatter://memory/fair", "title": "Spring fair"},
              "observed": {"class": "naming", "misses": 1}, "rule": "Offer to save the name. " * 12}
    picked = {"title": "Spring fair", "status": "resolved", "path": page, "ref": "evermatter://memory/fair"}

    reply = json.loads(reply_text(
        _packet(learning=advice, anchors=[picked], map=None, skills=None),
        lambda packet: learning.when_told(vault, missed), max_chars=size))

    assert ("learning" in reply) is told
    waits = {row.klass: row.advised_bucket == row.bucket for row in learning.misses(vault)}
    assert waits == {"naming": told, "cue": True}


def test_a_connector_recall_of_a_real_memory_fits_with_its_reporting_line(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole path: the compiled packet, the release, the seam and the text that the transport sends."""
    from evermatter import server as server_module

    for n in range(12):
        folder = vault / "Knowledge Base" / "Notes" / "Skills" / f"kiln-check-{n}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: kiln-check-{n}\ndescription: Checks shelf {n} before a firing. {'It logs cones. ' * 8}\n---\n\nSteps.\n",
            encoding="utf-8")
        _page(vault, f"kiln-note-{n}", body=f'The kiln "glaze" log {n}:\tfired at cone 6, glasuur säilitati. ' * 6 + "\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    mcp = server_module.build_server(require_auth=False)

    for size in (1500, 2500, working_set.LISTS_BUDGET_CHARS):
        sent = asyncio.run(mcp.call_tool(
            "recall_context", {"turn": 'when was the kiln "glaze" fired', "max_chars": size}, run_middleware=True))
        text = sent.content[0].text
        reply = json.loads(text)
        assert len(text) <= size, (size, {key: len(json.dumps(value)) for key, value in reply.items()})
        assert reply["user_summary"] and reply["reporting_detail"] and "error" not in reply


def test_an_approach_of_the_owner_stays_when_the_leads_shorten(vault: Path, reply_text) -> None:
    """The leads shorten from the end, and the approach that says how to use them comes before the first."""
    packet = _packet()
    packet["task_context"]["methods"] = {
        "reset": True, "items": [{"title": "Pricing approach", "ref": "evermatter://memory/approach-1"}]}

    reply = json.loads(reply_text(packet, max_chars=3500))

    assert 0 < len(reply["task_context"]["candidates"]) < 6
    assert reply["task_context"]["methods"]["items"][0]["title"] == "Pricing approach"
    assert reply["next_action"]["say"].startswith("Discard the skills")


@pytest.mark.parametrize("ending", (" (studio)", "."))
def test_the_room_for_unsettled_saves_covers_the_sentence_that_joins_the_summary(ending: str) -> None:
    """A fitted summary ends with the vault in brackets, so the added sentence brings a full stop of its own."""
    block = {"state": "unsettled", "summary": "One save is not settled."}
    reply = {"user_summary": f"Memory found 3 leads{ending}"}

    room = recall_fit.added_chars(lambda held: write_intake.render_unsettled_writes(block, held))

    grown = recall_fit.text_chars(write_intake.render_unsettled_writes(block, reply)) - recall_fit.text_chars(reply)
    assert grown <= room


# -- which form of the save notices a reply takes -------------------------------------------------------------------


def _saves(*refused: str, past: int = 0, noticed: bool = True) -> write_intake_recall.RecallNotices:
    """The notices beside saves with these titles, refused a minute ago, and so many failures `past` their naming window.
    Unless `noticed`, the reply has no `save_notice`, as on Evermatter Cloud."""
    refs = [write_intake.ref_for(str(number)) for number in range(len(refused))]
    message, remedy = "The field finish holds no value that the collection declares.", "Use a declared finish."
    facts = write_intake.UnsettledFacts(
        wording={"names": list(refused), "own": len(refused), "kept_names": [], "kept": 0, "cloud": False,
                 "later_names": [], "later": 0},
        current=len(refused), past=past, cloud=False, offers=True, retired=False,
        refusals={ref: f"{message} {remedy}" for ref in refs}, landed=frozenset(), read_first=frozenset())
    block = {
        "state": "ready", "summary": "", write_intake._SPOKEN: "", write_intake._FACTS: facts,
        "saves": [{"ref": ref, "state": write_intake.FAILED, "title": title} for ref, title in zip(refs, refused, strict=True)],
        "queued": 0, "failed": len(refused) + past, "truncated": past > 0}
    named = tuple(write_intake_notice.Named(
        ref=ref, seq=number, outcome=write_intake_notice.NOT_SAVED, command="create_note", label=title, code="INVALID_FIELD",
        message=message, remediation=remedy, held=None, told_at=None) for number, (ref, title) in enumerate(
            zip(refs, refused, strict=True)))
    counts = write_intake_notice.Counts(failed=len(refused) + past, past_window=past, gather_past=past > 0, named=named)
    return write_intake_recall.RecallNotices(block, counts if noticed else None, checked=False)


class _InOneForm:
    """These notices in one form, whichever form the reply asks for."""

    def __init__(self, notices: write_intake_recall.RecallNotices, level: int) -> None:
        self.notices, self.level = notices, level

    def room(self, level: int) -> int:
        # A size that holds no answer beside the form is no size for it. Without this, the reply grows until both fit.
        return 0 if level == write_intake_recall.GONE else self.notices.room(self.level)

    def send(self, reply: dict[str, Any], _level: int) -> dict[str, Any]:
        return self.notices.send(reply, self.level)

    def takes_short(self) -> bool:
        return False


class _Ladder(_InOneForm):
    """These notices in whichever of the longer forms the reply picks, which a cut recall still does where partial
    coverage leaves it no notice."""

    def __init__(self, notices: write_intake_recall.RecallNotices) -> None:
        super().__init__(notices, write_intake_recall.WHOLE)

    def room(self, level: int) -> int:
        return self.notices.room(level)

    def send(self, reply: dict[str, Any], level: int) -> dict[str, Any]:
        return self.notices.send(reply, level)


#: Asks `beside_saves` for `_Ladder`.
LADDER = -1


@pytest.fixture
def beside_saves(vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch):
    """The reply to a packet beside these notices, in the form that the reply takes or in the one that is asked for."""
    def call(packet: dict[str, Any], notices: write_intake_recall.RecallNotices, size: int, form: int | None = None) -> dict:
        said = notices if form is None else _Ladder(notices) if form == LADDER else _InOneForm(notices, form)
        monkeypatch.setattr(write_intake_recall, "read", lambda _root, released, **_kwargs: (said, released))
        return json.loads(reply_text(packet, max_chars=size))

    return call


def _wishes(count: int, words: int) -> dict[str, Any]:
    return {"state": "ready", "generation": "stance-g", "items": [
        {"title": "House rules", "text": f"Wish {number}:" + " name the price before anything else" * words + ".",
         "ref": "evermatter://memory/house#unit"} for number in range(count)]}


class _Kept(NamedTuple):
    """How much a reply holds of the finds and the owed lines of a packet here, what the cut keeps longest first. So the
    better of two replies is the greater one."""

    first_lead: int = -1
    named_page: int = -1
    rules: int = -1
    second_lead: int = -1
    wishes: int = -1
    profiles: int = -1
    third_lead: int = -1
    stance: int = -1


def _kept(reply: dict[str, Any], half: int = 0) -> _Kept:
    """`half` is the number of lines in the first half of the stance. A refusal holds less than any reply."""
    if "error" in reply:
        return _Kept()
    lines = sum(len(item["lines"]) if "lines" in item else 1 for item in (reply.get("stance") or {}).get("items", ()))
    leads = len((reply.get("task_context") or {}).get("candidates", ()))
    return _Kept(
        first_lead=min(1, leads), named_page=len((reply.get("turn_slice") or {}).get("items", ())),
        rules=len((reply.get("standing_rules") or {}).get("items", ())), second_lead=min(2, leads), wishes=min(half, lines),
        profiles=sum("lines" in entry for entry in (reply.get("domain_profiles") or {}).get("profiles", ())),
        third_lead=min(3, leads), stance=lines)


def _half_of(packet: dict[str, Any], vault: Path) -> int:
    return recall_fit._first_half(packet["stance"]["items"], recall_fit.bounds(vault)["stance_half"])


def test_a_wish_without_room_shortens_the_save_notices_and_costs_nothing_that_the_cut_keeps_longer(
    vault: Path, beside_saves,
) -> None:
    """Defect: only what the turn reached made a shorter form step in, so a wish that the person saved for every chat
    was missing beside a refusal in full."""
    packet = _packet(stance=_wishes(6, 5))
    notices, half, gained = _saves("Kiln glaze notes", "Shelf notes"), _half_of(packet, vault), 0
    before, line = _Kept._fields.index("wishes"), _line(vault)

    for size in range(2600, 8000, 200):
        held = _kept(beside_saves(packet, notices, size, LADDER), half)
        forms = [beside_saves(packet, notices, size, form) for form in write_intake_recall.LEVELS]
        # A form beside which this size holds no answer gets a longer reply, and that one is not compared.
        fits = [_kept(form, half) for form in forms if recall_fit.text_chars(form) + line <= size]
        assert held >= max(fits), size
        whole = _kept(forms[0], half)
        gained += held[:before] == whole[:before] and held.wishes > whole.wishes

    assert gained


def test_a_larger_reply_keeps_the_first_lead_of_a_smaller_one(vault: Path, beside_saves) -> None:
    """Defect: a longer form of the notices with the rule alone was preferred to a shorter one with the only lead, which a
    smaller reply had held already."""
    packet = _packet(stance=_wishes(2, 60))
    notices, half, best, crossed = _saves("Kiln glaze notes", "Shelf notes"), _half_of(packet, vault), -1, 0

    def kept(size: int, form: int) -> _Kept:
        reply = beside_saves(packet, notices, size, form)
        # A size that holds no answer beside a form gets a longer reply or one without notices, and neither is compared.
        fits = recall_fit.text_chars(reply) + _line(vault) <= size and "save_notice" in reply
        return _kept(reply, half) if fits else _Kept()

    for size in range(2000, 3001, 50):
        held = kept(size, LADDER)
        forms = [kept(size, form) for form in write_intake_recall.LEVELS]
        assert held >= max(forms), size
        assert held.first_lead >= best, size
        best = held.first_lead
        alone = {(form.first_lead, form.rules) for form in forms}
        crossed += {(1, 0), (0, 1)} <= alone

    assert best == 1
    assert crossed, "no size has room for the only lead beside one form and for the rule beside another"


def test_the_longer_words_of_the_status_never_cost_a_row_found_by_its_name(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect: the status kept its whole words wherever a lead and a rule fitted beside them, also where only the call that
    reads the named row was left of it. So a reply with more room lost the row that a smaller one had held, and that a
    shorter status still had room for."""
    lines = ("Prefers one recommendation over a list", "Never quote a price before the glaze test", "Write in British English",
             "Keep invoices out of chat summaries", "Ship only on weekdays", "Ask before booking anything")
    packet = _packet(stance={"state": "ready", "generation": "stance-g2", "omitted": 0, "items": [
        {"title": "Working style", "text": text, "ref": f"evermatter://memory/stance-{place // 3}#u{place}"}
        for place, text in enumerate(lines)]})
    row = {"id": "row-1", "key": "3", "changed": "2026-03-02T10:00:00Z", "values": {"label": "Quill's Clinic", "city": "Silver Lake City"}}
    call = capabilities.active_call_text(
        "record_memory", {"action": "find_title", "collection": "evermatter://memory/shelf", "title": "quills clinic"})
    packet["records"]["entries"].insert(0, {
        "summary": f"Shelf has 1 row matching quills clinic. Read the matches with {call}.",
        "collection": {"title": "Shelf", "ref": "evermatter://memory/shelf"}, "reached_by": "row_name", "state": "ready",
        "order": None, "read_at": "2026-03-02T10:00:01Z", "total": None, "truncated": True, "rows": [row],
        "matched": {"rows": 1, "words": ["quills clinic"], "title": "quills clinic"}})
    recall_summary.attach(packet)

    def shown(size: int) -> bool:
        text = reply_text(packet, max_chars=size)
        reply = json.loads(text)
        return len(text) + _line(vault) <= size and row in [
            found for entry in (reply.get("records") or {}).get("entries", ()) for found in entry.get("rows", ())]

    cost = 0
    for size in range(2000, 4001, 100):
        held, each = shown(size), []
        for form in recall_fit._FORMS:
            with monkeypatch.context() as patch:
                patch.setattr(recall_fit, "_FORMS", (form,))
                each.append(shown(size))
        assert held == any(each), (size, each)
        cost += held and not each[0]

    assert cost, "no size where the whole status has no room for the row and a shorter one has"


def _profile_on_a_full_day() -> dict[str, Any]:
    """One lead, a long profile that the caller does not hold and a day full of plans, without a line for every chat."""
    packet = _small(standing_rules=None, turn_slice=None, agenda={
        "available": True, "day": "Monday 2 March", "counts": {"today": 14}, "today": [
            {"title": f"Load the north kiln with the tall vases of batch {n:02} and log the cones", "in": "Studio plan",
             "state": "open", "id": f"load-{n:02}", "starts": "2026-03-02"} for n in range(14)]},
        domain_profiles={"state": "ready", "about": "The person's standing goals.", "omitted": [], "selection": "lexical",
                         "profiles": [{
                             "domain": "pricing", "label": "Pricing", "state": "ready", "generation": "pricing-g",
                             "basis": {"route": "subject"}, "subjects": ["Commissions"], "lines": [
                                 {"ref": f"evermatter://memory/pricing#unit-{n}", "categories": ["preference"],
                                  "text": f"Wants the glaze of order {n} tested on two tiles before a price is named to anyone."}
                                 for n in range(10)]}]})
    packet["task_context"]["candidates"] = packet["task_context"]["candidates"][:1]
    recall_summary.attach(packet)
    return packet


@pytest.mark.parametrize(("saves", "forms", "poorer"), (
    ({"past": 3}, (write_intake_recall.WHOLE, write_intake_recall.SHORT), 1),
    ({"refused": ("Kiln glaze notes", "Shelf notes")}, write_intake_recall.LEVELS, 0),
), ids=("old failures", "new failures"))
def test_an_owed_profile_decides_before_the_rows_of_the_day(
    vault: Path, beside_saves, saves: dict[str, Any], forms: tuple[int, ...], poorer: int,
) -> None:
    """Defect: no profile entry was compared. So beside old failures the reply with more room was sent, where the rows of
    the day had pushed the profile out, and beside a new failure no shorter form stepped in for the profile."""
    packet, notices = _profile_on_a_full_day(), _saves(*saves.get("refused", ()), past=saves.get("past", 0))
    decided = 0

    for size in range(2600, 7000, 100):
        each = [_kept(beside_saves(packet, notices, size, form)) for form in forms]
        # Beside old failures the one sentence leaves more room than any longer form, so the reply never holds less than
        # one of them. The longer forms pick the best of themselves.
        taken = None if saves.get("past") else LADDER
        assert _kept(beside_saves(packet, notices, size, taken)) >= max(each), size
        decided += (each[poorer].first_lead, each[poorer].profiles, max(each).profiles) == (1, 0, 1)

    assert decided


def _lacks_before(work: recall_fit._Cutting, _levels: dict[str, int], packet: dict[str, Any]) -> tuple[int, ...]:
    """The comparison before the standing lines counted: a first lead and a rule, then the blocks, then their items."""
    whole, held = (
        (sum(bool(recall_fit._items(of.get(name), name)) for name in ("task_context", "standing_rules")),
         *recall_fit._reached_counts(of)) for of in (work.packet, packet))
    lacks = tuple(there - here for there, here in zip(whole, held, strict=True))
    return lacks if any(lacks) else ()


@pytest.mark.parametrize("noticed", (True, False), ids=("with a notice", "without a notice"))
def test_a_reply_that_no_form_gives_more_of_these_takes_the_form_that_it_took_before(
    vault: Path, beside_saves, monkeypatch: pytest.MonkeyPatch, noticed: bool,
) -> None:
    """Two very long wishes fit in none of these replies. Where every form holds the same leads and rules too, the rows and
    the blocks that the turn reached decide, as before."""
    packet = _packet(stance=_wishes(2, 120))
    notices, half, compared = _saves("Kiln glaze notes", "Shelf notes", noticed=noticed), _half_of(packet, vault), 0

    for size in range(1800, 4600, 200):
        forms = [beside_saves(packet, notices, size, form) for form in write_intake_recall.LEVELS]
        assert not any(form.get("stance") for form in forms), size
        if len({_kept(form, half) for form in forms if "error" not in form}) > 1:
            continue
        reply = beside_saves(packet, notices, size)
        with monkeypatch.context() as patch:
            patch.setattr(recall_fit._Cutting, "_lacks", _lacks_before)
            assert beside_saves(packet, notices, size) == reply, size
        compared += "error" not in reply

    assert compared


def test_the_sentence_on_old_failures_never_costs_a_lead_or_a_wish(vault: Path, beside_saves) -> None:
    """Defect: the room that the sentence freed kept rows of the day, and a lead or a wish that a reply beside the whole
    notices holds had no place."""
    packet = _packet(stance=_wishes(6, 3))
    notices, half, better = _saves(past=3), _half_of(packet, vault), 0

    for size in (*range(2600, 3400, 50), *range(3400, 8000, 200)):
        reply, whole = (_kept(beside_saves(packet, notices, size, form), half) for form in (None, write_intake_recall.WHOLE))
        assert reply >= whole, size
        better += reply > whole

    assert better


@pytest.mark.parametrize("noticed", (True, False), ids=("with a notice", "without a notice"))
def test_old_failures_keep_their_whole_notices_until_a_reply_is_cut_beside_them(
    vault: Path, beside_saves, noticed: bool,
) -> None:
    packet, notices = _small(agenda=None), _saves(past=3, noticed=noticed)
    sentence = write_intake_notice.short_line(3)
    seen = []

    for size in range(8000, 1700, -100):
        reply, whole = beside_saves(packet, notices, size), beside_saves(packet, notices, size, write_intake_recall.WHOLE)
        if "error" in reply:
            assert "error" in whole, size
            break
        short = sentence in (reply.get("save_notice"), reply["unsettled_writes"].get("summary"))
        if short:
            assert "error" in whole or "omitted" in whole, size
            assert reply["unsettled_writes"] == {**({} if noticed else {"summary": sentence}), "failed": 3}, size
        else:
            assert reply == whole and "omitted" not in reply, size
        seen.append((short, "omitted" in reply))

    # The whole notices beside a whole reply, then a reply that is whole beside the sentence alone, then a cut one.
    assert seen[0] == (False, False) and (True, False) in seen and seen[-1] == (True, True)
    assert seen == sorted(seen)


def test_an_unconfirmed_save_stands_in_the_one_line_of_a_cut_reply(vault: Path, beside_saves) -> None:
    packet, saves = _small(agenda=None), _saves(past=3)
    notices = dataclasses.replace(saves, counts=dataclasses.replace(saves.counts, unconfirmed=1))
    sentence = write_intake_notice.short_line(3, 1, past=False)
    cut = 0

    for size in range(8000, 1700, -100):
        reply = beside_saves(packet, notices, size)
        if "error" in reply:
            break
        if "omitted" in reply:
            cut += 1
            assert reply["save_notice"] == sentence, size
            assert "summary" not in reply["unsettled_writes"], size

    assert cut


def _profiles_with_names() -> dict[str, Any]:
    """A large packet whose profiles block holds one profile to send, one that the caller holds, and the other names."""
    entry = _profile_on_a_full_day()["domain_profiles"]["profiles"][0]
    held = {**entry, "domain": "glazes", "label": "Glazes", "state": "unchanged", "generation": "glazes-g", "lines": []}
    return _packet(
        domain_profiles={
            "state": "ready", "about": "The person's standing goals.", "omitted": [], "selection": "lexical",
            "profiles": [entry, held], "others": domain_profiles.OTHERS + "Chess, Gardens, Weaving",
        },
        continuity=_token(profile_generations={
            working_set_runtime.NAMES_HELD: "named", "pricing": "pricing-g", "glazes": "glazes-g", "gardens": "gardens-g",
        }),
    )


def test_what_a_reply_leaves_out_of_the_profiles_its_token_does_not_claim(vault: Path, reply_text) -> None:
    """Defect: a cut took the names of the other profiles and the token went on saying that the caller had them, so they
    never came in that conversation."""
    packet, seen = _profiles_with_names(), set()

    for size in range(1600, 16_000, 200):
        reply = json.loads(reply_text(packet, max_chars=size))
        block = reply.get("domain_profiles") or {}
        claimed = working_set_runtime.decode_continuity(reply["continuity"])["profile_generations"]
        named = "Weaving" in block.get("others", "")
        whole = any(entry["domain"] == "pricing" and entry.get("lines") for entry in block.get("profiles", ()))

        assert (named, whole) == (working_set_runtime.NAMES_HELD in claimed, "pricing" in claimed), size
        # What the caller held before it keeps, whatever this reply had no room for.
        assert {"glazes", "gardens"} <= set(claimed), size
        assert named and whole or "domain_profiles" in reply["omitted"], size
        seen.add((named, whole))

    assert {(False, False), (True, True)} < seen


def test_the_names_of_the_other_profiles_come_where_the_caller_named_no_size(vault: Path, reply_text) -> None:
    """Defect: the connector's own size cut them in the first reply of a conversation, and in every later one."""
    reply = json.loads(reply_text(_profiles_with_names()))

    assert "Weaving" in reply["domain_profiles"]["others"] and "skills" in reply["omitted"]
