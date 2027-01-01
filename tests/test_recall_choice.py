"""What a default connector recall holds (OpenSpec choose-what-a-recall-holds).

Every seam case hands `bind_vault` the packet that an engine released, as the dispatcher does. The vault is invented.
"""
from __future__ import annotations

import copy
import dataclasses
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_recall_reply_fits import _packet, _saves, _skill, _token, beside_saves, reply_text  # noqa: F401 - fixtures
from test_recall_reply_fits_real import agenda_recall, agenda_store  # noqa: F401 - fixtures
from test_rest_api import _client

from evermatter import (
    context_catalogue,
    metrics,
    read_door,
    read_next_action,
    recall_choice,
    recall_fit,
    recall_summary,
    save_findings,
    working_set,
    working_set_runtime,
    working_set_state,
    write_intake_notice,
    write_intake_recall,
)

HOBBY = "how long does the blue glaze need to dry"
#: The same question about the day in three languages. No list of words knows any of them.
DAY = ("What do I have on today?", "Mida mul täna teha on?", "今日は何がありますか")


def _row(title: str, **changes: Any) -> dict[str, Any]:
    return {"title": title, "in": "House plan", "state": "open", "starts": "2026-03-02", **changes}


def _agenda() -> dict[str, Any]:
    return {
        "available": True, "day": "Monday 2 March",
        "counts": {"today": 2, "overdue": 1, "waiting": 1, "next_days": 2, "agreed_undated": 1},
        "today": [_row("Load the kiln"), _row("Call the plumber", **{"raise": True})],
        "overdue": [_row("Renew the permit")],
        "waiting": [_row("Await the quote")],
        "next_days": [_row("Order bathroom tiles"), _row("Book the van", **{"raise": True})],
        "agreed_undated": {"rows": [_row("Sort the shelf")], "move": "Raise these once."},
        "raise_rule": "The engine's own rule.",
    }


def _leads(*titles: str) -> dict[str, Any]:
    return {"state": "ready", "methods": {"items": []}, "candidates": [
        {"title": title, "description": "An invented page.", "ref": f"evermatter://memory/page-{n}",
         "read_ref": f"evermatter://memory/page-{n}"} for n, title in enumerate(titles)]}


def _vault_packet(*titles: str, **changes: Any) -> dict[str, Any]:
    """A packet of a vault with 40 skills, whose search found pages of these titles."""
    skills = [_skill(f"kiln-check-{n:02}", f"Checks shelf {n} before a firing and logs the cones used.") for n in range(39)]
    skills.append(_skill("glaze-drying", "Says how a glaze dries on each clay. " * 12 + "It ends with the drying table."))
    packet = _packet(**{
        "agenda": _agenda(), "task_context": _leads(*titles), "turn_slice": None, "records": None, "positions": None,
        "skills": {"state": "ready", "generation": "skills-g", "advice": "Open a skill that covers the turn and follow it.",
                   "names_advice": "Open a named skill by search.", "items": skills,
                   "names": {"skill": ["wheel-centring"]}, "omitted": 0},
    } | changes)
    recall_summary.attach(packet)
    return packet


@pytest.fixture
def ask(reply_text) -> Callable[..., dict[str, Any]]:  # noqa: F811
    def call(turn: str | None, packet: dict[str, Any], **arguments: Any) -> dict[str, Any]:
        return json.loads(reply_text(packet, turn=turn, **arguments))

    return call


def _titles(reply: dict[str, Any], *parts: str) -> set[str]:
    block = reply.get("agenda") or {}
    parts = parts or ("today", "overdue", "waiting", "next_days")
    return {row["title"] for part in parts for row in block.get(part, ())}


def _skills(reply: dict[str, Any]) -> set[str]:
    return {item["name"] for item in (reply.get("skills") or {}).get("turn_items", ())}


def _named(reply: dict[str, Any]) -> list[str]:
    return [name for group in ((reply.get("skills") or {}).get("names") or {}).values() for name in group]


# -- the lists ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("detail", ("compact", "full"))
def test_a_hobby_question_brings_what_bears_on_it_and_no_general_list(ask, detail: str) -> None:
    packet = _vault_packet("Blue glaze drying times", "Clay suppliers")
    reply = ask(HOBBY, packet, continuity=_token(), response_detail=detail)

    assert [lead["title"] for lead in reply["task_context"]["candidates"]] == ["Blue glaze drying times", "Clay suppliers"]
    assert _skills(reply) == {"glaze-drying"} and not _named(reply)
    assert reply["skills"]["turn_items"][0]["summary"].endswith("drying table.")
    assert "map" not in reply and "agenda" not in reply
    assert reply["stance"] and reply["standing_rules"]
    assert "other skills" in reply["not_shown"] and "map of topics" in reply["not_shown"] and "agenda" in reply["not_shown"]
    assert "response_detail" in reply["not_shown"] and "without a turn" in reply["not_shown"]
    assert "omitted" not in reply


def test_the_first_reply_names_every_skill_once_and_a_later_one_none(ask) -> None:
    packet = _vault_packet("Blue glaze drying times")
    every = {item["name"] for item in packet["skills"]["items"]} | {"wheel-centring"}

    first = ask(HOBBY, packet)
    assert sorted(_named(first) + list(_skills(first))) == sorted(every)
    assert first["skills"]["names_advice"]

    later = ask(HOBBY, packet, continuity=first["continuity"])
    assert not _named(later) and _skills(later) == _skills(first)


def test_a_map_line_that_carries_a_found_row_stays(ask) -> None:
    line = {"kind": context_catalogue.KIND_COLLECTION, "title": "Glaze log", "ref": "evermatter://memory/glaze-log",
            "state": {"source": working_set_state.RECORDS, "text": "Blue glaze: dried two days."}}
    packet = _vault_packet("Clay suppliers")
    packet["map"]["items"].insert(7, line)

    reply = ask(HOBBY, packet, continuity=_token())
    assert reply["map"]["items"] == [line]


@pytest.mark.parametrize("arguments", ({"turn": None}, {"turn": "", "max_chars": 1500}), ids=("no turn", "a small size"))
def test_a_recall_without_a_message_opens_every_list_and_is_never_folded(ask, arguments: dict[str, Any]) -> None:
    packet = _vault_packet("Blue glaze drying times")
    reply = ask(packet=packet, response_detail="compact", **arguments)

    for name in ("skills", "map", "agenda"):
        whole = recall_summary.project(packet)[name]
        assert reply[name] == whole, name
    assert "not_shown" not in reply and "omitted" not in reply


def test_a_focus_is_a_message(ask) -> None:
    reply = ask("continue", _vault_packet("Blue glaze drying times"), continuity=_token(), conversation={"focus": HOBBY})
    assert _skills(reply) == {"glaze-drying"} and "map" not in reply


def test_nothing_that_the_release_withheld_shows_as_a_name_or_a_count(ask) -> None:
    """The choice reads the released packet alone, so a vault with a withheld skill gives the same reply as one without it."""
    packet = _vault_packet("Blue glaze drying times")
    fewer = copy.deepcopy(packet)
    fewer["skills"]["items"] = fewer["skills"]["items"][1:]

    assert ask(HOBBY, packet, continuity=_token())["not_shown"] == ask(HOBBY, fewer, continuity=_token())["not_shown"]
    assert "kiln-check-00" not in json.dumps(ask(HOBBY, fewer))


def test_the_token_claims_no_list_that_was_chosen_down(ask) -> None:
    packet = _vault_packet("Blue glaze drying times", continuity=_token(
        map_generation="map-g", skills_generation="skills-g", stance_generation="stance-g"))
    held = working_set_runtime.decode_continuity(ask(HOBBY, packet)["continuity"])

    assert not held.get("map_generation") and not held.get("skills_generation")
    assert held["stance_generation"] == "stance-g"


def test_the_next_step_speaks_of_the_skills_that_the_reply_lists(ask) -> None:
    packet = _vault_packet("Blue glaze drying times")
    packet["next_action"] = {"state": "skill_check", "say": f"{read_next_action.SKILLS_LISTED} If one covers this turn, open it."}

    chosen = ask(HOBBY, packet, continuity=_token())["next_action"]["say"]
    assert chosen.startswith(read_next_action.SKILLS_CHOSEN) and read_next_action.SKILLS_LISTED not in chosen
    without = ask("zzxq plorv", packet, continuity=_token())
    assert "skills" not in without and read_next_action.SKILLS_LISTED not in json.dumps(without)


# -- the agenda -----------------------------------------------------------------------------------------------------


def test_the_first_reply_reminds_of_what_is_due_and_says_what_a_reminder_is(ask) -> None:
    reply = ask(HOBBY, _vault_packet("Blue glaze drying times"))
    block = reply["agenda"]

    assert _titles(reply) == {"Load the kiln", "Call the plumber", "Renew the permit", "Book the van"}
    assert [row["title"] for row in block["agreed_undated"]["rows"]] == ["Sort the shelf"]
    assert block["raise_rule"] == recall_choice.REMINDERS
    assert block["counts"] == {"today": 2, "overdue": 1, "next_days": 1, "agreed_undated": 1}
    assert "Agenda for" not in reply["user_summary"]


def test_a_later_reply_repeats_no_reminder_and_brings_what_is_related(ask) -> None:
    packet = _vault_packet("Blue glaze drying times")
    first = ask(HOBBY, packet)
    assert "agenda" not in ask(HOBBY, packet, continuity=first["continuity"])

    by_its_title = ask("which tiles fit the kitchen", _vault_packet("Kitchen tiles"), continuity=first["continuity"])
    assert _titles(by_its_title) == {"Order bathroom tiles"} and "raise_rule" not in by_its_title["agenda"]
    by_its_plan = ask("what is left on the house", _vault_packet("House plan"), continuity=first["continuity"])
    assert _titles(by_its_plan) == _titles({"agenda": _agenda()})


@pytest.mark.parametrize("turn", DAY)
def test_a_question_about_the_day_brings_the_agenda_in_any_language(ask, turn: str) -> None:
    """The search still gives something for it, and no lead that it gives bears on the question."""
    packet = _vault_packet("Clay suppliers", "Stall insurance")
    first = ask(turn, packet)
    assert _titles(first) == _titles({"agenda": _agenda()}) and first["agenda"]["counts"] == _agenda()["counts"]

    later = ask(turn, packet, continuity=first["continuity"])
    assert _titles(later) == {"Load the kiln", "Call the plumber", "Renew the permit"}
    assert later["agenda"]["counts"]["next_days"] == 2 and "agenda" in later["not_shown"]


def test_an_engines_reason_decides_whether_a_lead_bears_on_the_message(ask) -> None:
    packet = _vault_packet("Load the kiln")
    packet["task_context"]["candidates"][0]["because"] = {"reason": "words", "of": "on"}
    assert ask("Load on today?", packet, continuity=_token())["agenda"]["today"]
    packet["task_context"]["candidates"][0]["because"] = {"reason": "close"}
    assert "today" not in (ask("Mida teha?", packet, continuity=_token()).get("agenda") or {})


def test_an_agenda_that_could_not_be_read_stays(ask) -> None:
    unread = {"available": False, "reason": "warming"}
    assert ask(HOBBY, _vault_packet("Blue glaze drying times", agenda=unread), continuity=_token())["agenda"] == unread


def test_the_engines_own_agenda_is_whole_for_a_question_about_the_day(agenda_recall) -> None:  # noqa: F811
    """The same through an engine, which finds pages for any message."""
    whole = agenda_recall("", None, grows=True)["agenda"]
    asked = agenda_recall("Mida mul täna teha on?", None)["agenda"]
    assert whole["counts"]["today"] and asked["counts"] == whole["counts"]
    assert asked["today"] == whole["today"]


# -- the saves ------------------------------------------------------------------------------------------------------


@pytest.fixture
def saves(vault: Path, reply_text, monkeypatch: pytest.MonkeyPatch):  # noqa: F811
    def call(notices: write_intake_recall.RecallNotices, turn: str, packet: dict[str, Any], **arguments: Any) -> dict[str, Any]:
        monkeypatch.setattr(write_intake_recall, "read", lambda _root, released, **_kwargs: (notices, released))
        return json.loads(reply_text(packet, turn=turn, **arguments))

    return call


@pytest.mark.parametrize("noticed", (True, False), ids=("with a notice", "without a notice"))
def test_a_save_that_is_not_settled_is_told_once_beside_an_answer(saves, noticed: bool) -> None:
    packet, notices = _vault_packet("Blue glaze drying times"), _saves("Studio log", noticed=noticed)
    told = "save_notice" if noticed else "unsettled_writes"

    first = saves(notices, HOBBY, packet)
    assert told in first
    # The engine mints a new token on every call and knows nothing of the saves, so the seam carries the digest on.
    later = saves(notices, HOBBY, packet, continuity=first["continuity"])
    assert "save_notice" not in later and "unsettled_writes" not in later
    assert "save_notice" not in saves(notices, HOBBY, packet, continuity=later["continuity"])
    assert told in saves(_saves("Studio log", "Glaze log", noticed=noticed), HOBBY, packet, continuity=later["continuity"])


def test_old_failures_come_only_to_a_message_that_reached_nothing(saves) -> None:
    packet, notices = _vault_packet("Blue glaze drying times"), _saves(past=3)
    assert "save_notice" not in saves(notices, HOBBY, packet)
    for turn in ("did my saves go through", "kas mu salvestused õnnestusid"):
        assert saves(notices, turn, packet, continuity=_token())["save_notice"], turn


def test_a_wrong_save_is_told_every_time(saves) -> None:
    wrong = save_findings.Said(lines=("A save was found wrong: Studio log.",), without_names=("A save was found wrong.",))
    notices = dataclasses.replace(_saves(past=3), wrong=wrong)
    packet = _vault_packet("Blue glaze drying times")
    first = saves(notices, HOBBY, packet)
    for reply in (first, saves(notices, HOBBY, packet, continuity=first["continuity"])):
        assert "Studio log" in reply["save_notice"] and "3" not in reply["save_notice"]


def test_a_reply_without_room_for_the_notices_does_not_claim_them(saves) -> None:
    packet, notices = _vault_packet("Blue glaze drying times"), _saves("Studio log")
    small = saves(notices, HOBBY, packet, max_chars=500)
    held = working_set_runtime.decode_continuity(small["continuity"]) or {}
    assert ("save_notice" in small) is ("save_notice" in held)
    assert "save_notice" in saves(notices, HOBBY, packet, continuity=small["continuity"]) or "save_notice" in small


def test_saves_that_could_not_be_read_are_told_every_time() -> None:
    unread = write_intake_recall.RecallNotices(None, write_intake_notice.Counts(unknown=True), checked=False)
    assert unread.told() is None and unread.whole(reached=True, held="any") == write_intake_recall.WHOLE


# -- the ceiling ----------------------------------------------------------------------------------------------------


def _large() -> dict[str, Any]:
    return _vault_packet(*(f"Blue glaze {n}" for n in range(30)), task_context={
        "state": "ready", "methods": {"items": []}, "candidates": [
            {"title": f"Blue glaze {n}", "description": f"What batch {n} did, by clay and by day. " * 30,
             "ref": f"evermatter://memory/blue-{n}", "read_ref": f"evermatter://memory/blue-{n}"} for n in range(30)]})


def test_a_reply_above_the_ceiling_folds_its_weakest_parts_to_a_line(ask) -> None:
    metrics.reset()
    reply = ask(HOBBY, _large(), continuity=_token())
    leads = reply["task_context"]["candidates"]

    assert recall_fit.text_chars(reply) <= working_set.MAX_BUDGET_CHARS
    # Each page is still named, the first ones with their text.
    assert [lead["title"] for lead in leads] == [f"Blue glaze {n}" for n in range(30)]
    whole = ["description" in lead for lead in leads]
    assert whole[0] and not whole[-1] and whole == sorted(whole, reverse=True)
    assert reply["standing_rules"]["items"] and reply["omitted"] == ["task_context"]
    assert "evermatter_recall_folds_total" in json.dumps(metrics.render_json())


def test_a_larger_size_never_holds_less_than_a_smaller_one() -> None:
    """A status form that kept one bare lead once stopped the larger sizes from holding more."""
    packet = recall_choice.choose(_large(), HOBBY, first=True, own_chars=800)

    def amounts(reply: dict[str, Any]) -> dict[str, int]:
        leads = reply.get("task_context", {}).get("candidates", ())
        return {
            "leads": len(leads), "whole leads": sum("description" in lead for lead in leads),
            "rules": len(reply.get("standing_rules", {}).get("items", ())),
            "stance": len(reply.get("stance", {}).get("items", ())),
            "due": sum(len(reply.get("agenda", {}).get(part, ())) for part in ("today", "overdue")),
            "skills": len((reply.get("skills") or {}).get("turn_items", ())), "names": len(_named(reply)),
            "policy": recall_fit.text_chars(reply["capture_policy"]),
        }

    before = None
    for size in range(1000, 20001, 200):
        now = amounts(recall_fit.fit(packet, {}, size).reply)
        assert before is None or all(now[name] >= held for name, held in before.items()), (size, before, now)
        before = now
    assert before["whole leads"] > 5


def test_a_size_that_holds_not_even_the_first_find_is_exceeded_and_never_refused(ask) -> None:
    reply = ask(HOBBY, _large(), continuity=_token(), max_chars=500)
    assert "error" not in reply and len(reply["task_context"]["candidates"]) == 1
    assert reply["capture_policy"]["say"]


def test_the_reason_that_an_engine_sends_outranks_the_place_of_a_part() -> None:
    packet = _large()
    packet["task_context"]["candidates"][-1]["because"] = {"reason": "close"}
    leads = recall_fit.fit(packet, {}, 9000).reply["task_context"]["candidates"]
    assert "description" in leads[-1] and "description" not in leads[-2]


# -- the other doors ------------------------------------------------------------------------------------------------


def test_the_rest_door_chooses_as_the_connector_does(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hook reads through REST and replaces the whole block where it is too long, so the choice happens there too."""
    packet = _vault_packet("Blue glaze drying times")
    monkeypatch.setattr(read_door, "command_dispatcher", lambda: lambda *_args, **_kwargs: copy.deepcopy(packet))
    client = _client(vault, monkeypatch, EVERMATTER_REST_API_KEY="service-key")

    def call(**body: Any) -> dict[str, Any]:
        answer = client.post("/api/activate_context", json=body, headers={"Authorization": "Bearer service-key"})
        assert answer.status_code == 200, answer.text
        return answer.json()["data"]

    chosen = call(turn=HOBBY, continuity=_token())
    assert "map" not in chosen and "agenda" not in chosen and _skills(chosen) == {"glaze-drying"}
    # A session start has no turn, and holds every list.
    listed = call(turn="")
    assert all(listed[name] == packet[name] for name in ("map", "agenda", "skills"))
