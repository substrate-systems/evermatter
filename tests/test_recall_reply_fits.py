"""The connector's recall reply fits the caller's `max_chars` (OpenSpec fit-recall-replies-to-their-size).

`max_chars` bounded only the packet's own material. The list of skills and collections, the saving policy, the rows
and the notices each had a bound of their own beside it, so a caller could not get a short reply. Every seam case
hands `bind_vault` the packet that an engine released, as the dispatcher does, so none depends on which engine
compiled it.
"""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp.tools.base import default_serializer
from test_context_catalogue import _built, _page

from evermatter import (
    command_surface,
    commands,
    disk_report,
    lexstore,
    recall_summary,
    release_notes,
    reporting_detail,
    served_context,
    serving_vault,
    working_set,
    working_set_runtime,
    writer_lease,
)
from evermatter.governance import principal

TURN = "how do i price a commissioned vase for the spring fair"
SIZES = (500, 2500, 6000, 8000)
SUFFIX = "(personal Evermatter)"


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
            "agreed_undated": {"items": [{"title": "Sort the glaze shelf"}], "move": "Raise these once."},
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
        "capture_policy": {"mode": "ask", "text": "Ask before you save anything the owner did not ask for. " * 50},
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


@pytest.fixture
def reply_text(vault: Path, monkeypatch: pytest.MonkeyPatch):
    """The text that the connector's tool returns for a released packet, before the transport's reporting line."""
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    command = command_surface.resolve_command("activate_context", commands.PRODUCT_COMMANDS)
    bound = command_surface.bind_vault(command.leaf, vault, command=command)

    def call(released: dict[str, Any], **arguments: Any) -> str:
        monkeypatch.setattr(writer_lease, "invoke_command", lambda *args, **kwargs: copy.deepcopy(released))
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
    # The smallest size has no room for the agenda's counts beside the rest of the status: its own case is below.
    text = reply_text(_packet(agenda=None) if size == 500 else _packet(), max_chars=size)

    assert len(text) + _line(vault) <= size
    reply = json.loads(text)
    assert "error" not in reply
    assert reply["user_summary"].endswith(SUFFIX)
    assert reply["limits"] and reply["next_action"]["say"]
    assert reply["store"] == serving_vault.block(vault)


@pytest.mark.parametrize("size", SIZES)
def test_escaped_and_non_latin_text_is_measured_as_it_is_sent(vault: Path, reply_text, size: int) -> None:
    """A bound that counts a page's own characters misses the escapes that JSON adds to quotes, tabs and newlines."""
    body = 'Glasuur "tume"\t\\ kihid\n計画を確認 öö 🏺 ' * 5
    packet = _packet(
        **{"agenda": None} if size == 500 else {},
        task_context={"state": "ready", "candidates": [
            {"title": f"Märge {n}", "description": body, "ref": f"evermatter://memory/n-{n}"} for n in range(12)
        ], "methods": {"items": []}},
        standing_rules={"state": "ready", "items": [{"title": "Reegel", "text": body, "ref": "evermatter://memory/r#u"}]},
    )

    text = reply_text(packet, max_chars=size)

    assert len(text) + _line(vault) <= size
    assert "error" not in json.loads(text)


@pytest.mark.parametrize("size", (2500, 6000))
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
    # The step that names the skills yields to a lead in the shorter reply; the block's own advice says the same.
    assert size == 2500 or reply["next_action"]["state"] == "skill_check"
    assert reply["task_context"]["candidates"]


def test_the_engines_own_items_for_the_turn_come_first(vault: Path, reply_text) -> None:
    """The items that the engine picked for the turn went with the list that they stand beside."""
    packet = _packet()
    packet["skills"]["turn_items"] = [_skill("Fee table", "Rates for the studio's outside work.")]

    reply = json.loads(reply_text(packet, max_chars=2500))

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
    assert not {"map", "stance", "capture_policy"} & set(reply)
    assert reply["turn_slice"]["items"] and reply["standing_rules"]["items"]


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

    reply = json.loads(reply_text(packet, max_chars=2500))

    assert reply["turn_slice"]["items"]
    # The sixteen rows that left join the one that the agenda had already cut.
    assert reply["agenda"]["counts"]["today"] == 17 and reply["agenda"]["cut"]["rows"] == 17
    assert "today" not in reply["agenda"] and "agenda" in reply["omitted"]
    # The rule against raising agreed follow-ups in a crisis went with their part, so their count goes with it.
    assert "agreed_undated" not in reply["agenda"]["counts"]


@pytest.mark.parametrize("size", SIZES)
def test_a_cut_reply_names_each_cut_block_and_says_so_in_words(vault: Path, reply_text, size: int) -> None:
    """A block that is absent without a word reads as memory that holds nothing."""
    packet = _packet(agenda=None) if size == 500 else _packet()
    whole = recall_summary.project(copy.deepcopy(packet))

    reply = json.loads(reply_text(packet, max_chars=size))

    if size > 500:
        # At the smallest size the list of names yields to the sentences, which cover every block.
        gone = {name for name in whole if name not in reply}
        assert "skills" in reply["omitted"] and gone <= set(reply["omitted"])
    assert "cut " in reply["user_summary"].lower()
    assert "may still be in memory" in " ".join(reply["limits"])
    # The saving policy did not fit, so the reply says to read the settings before an unasked save.
    assert "memory_settings" in " ".join(reply["limits"])


def test_a_reply_that_cut_the_rows_does_not_say_it_holds_every_row(vault: Path, reply_text) -> None:
    packet = _packet(missing=[{"block": "map", "reason": "budget"}])
    packet["records"]["entries"][0]["rows"] *= 20
    assert "holds every row" in " ".join(packet["limits"])

    reply = json.loads(reply_text(packet, max_chars=2500))

    assert "records" in reply["omitted"]
    assert "holds every row" not in " ".join(reply["limits"])


def test_rows_shorten_by_whole_collections_and_the_block_counts_them(vault: Path, reply_text) -> None:
    """A sum beside part of its rows misleads, and a count of 0 left out beside a dropped collection is wrong."""
    packet = _packet()
    small = packet["records"]["entries"][0]
    large = copy.deepcopy(small)
    large["collection"] = {"title": "Clay deliveries", "ref": "evermatter://memory/clay"}
    large["rows"] *= 20
    packet["records"]["entries"].append(large)

    reply = json.loads(reply_text(packet))

    assert reply["records"]["entries"] == [small] and reply["records"]["omitted"] == 1
    assert "records" in reply["omitted"]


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
        # The smallest reply is refused whole where the order does not fit; it is never sent without it.
        assert "error" in reply if size == 500 else "Discard" in reply["next_action"]["say"], size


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


def test_room_is_kept_for_the_save_notice_that_the_transport_adds(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import write_intake, write_intake_notice

    notice = "Two saves still wait for you. " * 10
    monkeypatch.setattr(write_intake, "drainer_for", lambda root: object())
    monkeypatch.setattr(write_intake_notice, "save_notice", lambda root, who: notice)

    reply = json.loads(reply_text(_packet(), max_chars=2500))

    sent = write_intake_notice.with_save_notice(reply, notice)
    assert len(default_serializer(sent)) + _line(vault) <= 2500


def test_an_update_notice_counts_as_told_only_when_the_reply_carries_it(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A notice recorded as told on a reply that had no room for it would never reach the person."""
    monkeypatch.setattr(release_notes, "running_version", lambda: "9.9.9")
    monkeypatch.setattr(release_notes, "releases", lambda: [SimpleNamespace(
        parsed=release_notes.parse_version("9.9.9"), notes=[SimpleNamespace(text="Short replies now fit. " * 8)])])
    monkeypatch.setattr(command_surface, "gateway_app_id", lambda: "app-one")
    release_notes._record(vault, "app-one", release_notes.parse_version("1.0.0"), "1.0.0")

    assert "update_notice" not in json.loads(reply_text(_packet(), max_chars=500))
    assert json.loads(reply_text(_packet(), max_chars=8000))["update_notice"]["version"] == "9.9.9"
    assert "update_notice" not in json.loads(reply_text(_packet(), max_chars=8000))


def test_a_status_that_cannot_fit_is_a_refusal_that_says_what_to_change(
    vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reply that dropped its status to fit would still have looked like a finished recall."""
    notice = {"say": "Evermatter Cloud restarts tonight for an upgrade. " * 12}
    monkeypatch.setattr(command_surface, "gateway_service_notice", lambda: notice)
    recorded = served_context_row(vault)

    reply = json.loads(reply_text(_packet(served_context_id=recorded), max_chars=500))

    assert "RECALL_NEEDS_ROOM" in json.dumps(reply)
    assert "max_chars" in json.dumps(reply["error"] if isinstance(reply["error"], str) else reply)
    assert reply["store"] == serving_vault.block(vault)
    assert "task_context" not in reply and "omitted" not in reply
    # Nothing was delivered, so nothing stays recorded as served.
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        assert served_context.read(vault, served_context_id=recorded)["state"] == "absent"


def test_a_reply_that_fits_is_the_reply_of_today(vault: Path, reply_text) -> None:
    """The fit changes nothing for a small memory: the same fields, in the same order, byte for byte."""
    packet = _packet(capture_policy=None, map=None, records=None)
    packet["skills"] = {**packet["skills"], "items": packet["skills"]["items"][:3], "names": {}, "omitted": 0}
    recall_summary.attach(packet)

    text = reply_text(packet)

    today = recall_summary.project(copy.deepcopy(packet)) | {"store": serving_vault.block(vault)}
    assert text == default_serializer(today)


def test_full_detail_is_the_whole_packet_at_any_size(vault: Path, reply_text) -> None:
    """A caller that asks for the whole packet by name gets it, and so do REST and the CLI, which skip this seam."""
    packet = _packet()

    text = reply_text(packet, max_chars=500, response_detail="full")

    today = recall_summary.project(copy.deepcopy(packet), "full") | {"store": serving_vault.block(vault)}
    assert text == default_serializer(today)


def served_context_row(vault: Path, packet: dict[str, Any] | None = None) -> str:
    """The row that the release wrote for the whole packet, before the connector fitted its reply."""
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        recorded = served_context.append(vault, packet or _packet())
    assert recorded
    return recorded


def test_a_cut_block_is_not_recorded_as_delivered(vault: Path, reply_text) -> None:
    """The token and the served row claimed a list and a map that the reply had cut, so no later reply sent them."""
    recorded = served_context_row(vault)

    reply = json.loads(reply_text(_packet(served_context_id=recorded)))

    assert reply["served_context_id"] == recorded and {"map", "skills"} <= set(reply["omitted"])
    held = working_set_runtime.decode_continuity(reply["continuity"])
    assert held is not None and held["thread"] == "t" * 22
    assert "map_generation" not in held and "skills_generation" not in held
    with principal.request_scope(principal.owner_principal(surface="mcp")):
        row = served_context.read(vault, served_context_id=recorded)["record"]
    assert row["map_generation"] is None and row["skills_generation"] is None
    assert len(row["task_context"]["candidates"]) == len(reply["task_context"]["candidates"])


def test_a_whole_block_stays_attested_beside_a_cut_one(vault: Path, reply_text) -> None:
    reply = json.loads(reply_text(_packet(map=None)))

    assert "stance" not in reply["omitted"]
    held = working_set_runtime.decode_continuity(reply["continuity"])
    assert held["stance_generation"] == "stance-g" and "skills_generation" not in held


@pytest.mark.parametrize("size, told", ((2500, False), (8000, True)))
def test_a_vocabulary_notice_is_told_only_when_the_reply_carries_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch, size: int, told: bool,
) -> None:
    """The notice comes once per change; recorded at release, a reply that cut it was the only one to hold it."""
    from evermatter import vocabulary_delta

    delivered: list[str] = []
    block = {"entries": [{"registry": "relations", "key": "studio.fires", "label": "fires"}]}
    monkeypatch.setattr(disk_report, "warning", lambda root: None)
    monkeypatch.setattr(vocabulary_delta, "pending", lambda *args, **kwargs: SimpleNamespace(block=block))
    monkeypatch.setattr(vocabulary_delta, "deliver", lambda *args, **kwargs: delivered.append("told") or block)
    packet = _packet(map=None, capture_policy=None)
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


@pytest.mark.parametrize("size, told", ((500, False), (2500, False), (8000, True)))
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
    due = [episode_nudge.on_activation(vault) for _ in range(episode_nudge.EPISODE_NUDGE_ACTIVATIONS)][-1]
    assert due and episode_nudge.on_activation(vault) is None

    reply = json.loads(reply_text(_packet(episode_due=due, capture_policy=None, map=None), max_chars=size))

    assert ("episode_due" in reply) is told
    assert (episode_nudge.on_activation(vault) is None) is told
    episode_nudge.reset_state()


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

    for size in (500, 2500, working_set.DEFAULT_BUDGET_CHARS):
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
