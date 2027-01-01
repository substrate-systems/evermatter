"""The standing lines that a cut recall owes its caller (OpenSpec keep-owed-lines-longer-than-later-leads).

A reply that had to be cut gave up the person's standing lines before the sixth lead, and said nothing of it. Every
case here cuts a released packet with `recall_fit.fit` alone. `test_recall_reply_fits.py` holds the cases of the size
itself, and `test_recall_owed_lines_real.py` those whose packet or whose references come from a stored memory.
"""
from __future__ import annotations

import copy
import json
from collections.abc import Callable, Iterable, Iterator
from functools import reduce
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from evermatter import (
    agenda,
    capabilities,
    domain_profiles,
    prominence,
    recall_fit,
    recall_summary,
    records_digest,
    serving_vault,
    stance,
    working_set_runtime,
)

TURN = "what shall i cook for the two guests on friday"
WISHES = ("Never uses exclamation marks.", "Gives prices with tax.", "Signs with the first name.")
HOUSE, COOKING, GARDEN = (f"evermatter://memory/{name}" for name in ("house-rules", "cooking-page", "garden-page"))
SIZES = range(500, 8001, 50)
MISSING = "standing line"
DAY = ("today", "overdue")


@pytest.fixture(autouse=True)
def _served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A summary names the vault that the process serves, which an earlier test may have bound."""
    monkeypatch.setattr(serving_vault, "_BOUND", [tmp_path])


# --------------------------------------------------------------------------- #
# The packets
# --------------------------------------------------------------------------- #


def _lines(page: str, texts: Iterable[str | dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"ref": f"{page}#unit-{n}", **(text if isinstance(text, dict) else {"text": text})}
            for n, text in enumerate(texts)]


def _stance(*texts: str | dict[str, Any], omitted: int = 0) -> dict[str, Any]:
    return {"state": "ready", "generation": "stance-g", "items": _lines(HOUSE, texts), "omitted": omitted, "expired": 0}


def _entry(label: str, page: str, *texts: str | dict[str, Any], **changes: Any) -> dict[str, Any]:
    texts = tuple({"categories": ["preference"], "text": text} if isinstance(text, str) else text for text in texts)
    return {"domain": label.lower(), "label": label, "state": "ready", "generation": f"{label}-g",
            "basis": {"route": "words"}, "subjects": ["Friday dinner"], "lines": _lines(page, texts)} | changes


def _held(label: str) -> dict[str, Any]:
    """An entry whose lines the caller has."""
    return {"domain": label.lower(), "label": label, "state": "unchanged", "generation": f"{label}-g"}


def _profiles(*entries: dict[str, Any], omitted: Iterable[dict[str, Any]] = (), **changes: Any) -> dict[str, Any]:
    return {"state": "ready", "about": "The person's standing goals, and at length how to add one. " * 12,
            "profiles": list(entries), "omitted": list(omitted), "selection": "lexical"} | changes


def _leads(count: int, said: str = "What was cooked for guests, and what they left. " * 6) -> dict[str, Any]:
    return {"state": "ready", "candidates": [
        {"title": f"Dinner {n}", "description": said, "ref": f"evermatter://memory/dinner-{n}",
         "read_ref": f"Notes/Dinners/dinner-{n}.md"} for n in range(count)
    ], "methods": {"items": []}}


def _rows(part: str, count: int) -> list[dict[str, Any]]:
    return [{"title": f"Order the fish {n}, {part}", "in": "Kitchen plan", "state": "open", "starts": "2026-03-02",
             "id": f"{part}-{n}"} for n in range(count)]


def _agenda(**counts: int) -> dict[str, Any]:
    """An agenda with so many rows in each part, all served."""
    return {"available": True, "day": "Monday 2 March",
            "counts": {**counts, agenda.ENDED: 1, agenda.AGREED_UNDATED: 3}, "plans": ["Kitchen plan"],
            **{part: _rows(part, count) for part, count in counts.items()}, agenda.ENDED: ["Sharpen the knives"],
            agenda.AGREED_UNDATED: {"rows": [
                {"title": "Sort the spice shelf", "in": "Kitchen plan", "state": "open", "id": "agreed-0"},
                {"title": "Oil the boards", "in": "Kitchen plan", "state": "open", "id": "agreed-1"}],
                "more": 1, "read": {"plans": {"Garden plan": 1}}, "move": "Raise these once."}}


def _later_rows(block: dict[str, Any]) -> list[str]:
    """The agenda's rows beyond the day, in the order in which they come back."""
    return [*(row["id"] for part in ("waiting", "next_days") for row in block.get(part, ())), *block.get(agenda.ENDED, ()),
            *(row["id"] for row in block.get(agenda.AGREED_UNDATED, {}).get("rows", ()))]


def _token(**fields: Any) -> str:
    return working_set_runtime.encode_continuity(
        identity="i" * 16, roles_hash="r" * 16, conventions_hash="c" * 16, generation=7, refs=[], roles=[],
        **{"stance_generation": "stance-g", "profile_generations": {"cooking": "Cooking-g", "garden": "Garden-g"}} | fields)


def _packet(**blocks: Any) -> dict[str, Any]:
    packet = {
        "standing_rules": {"state": "empty", "supersession": "checked", "items": [], "overflow_refs": [], "omitted": 0},
        "task_context": _leads(10), "continuity": _token(), "abstained": False,
        "next_action": {"state": "task_read", "tool": "read_page", "say": "Use read_page to open a read ref from the "
                        "task context before relying on it. Read its scope."},
    } | blocks
    packet = {key: value for key, value in packet.items() if value is not None}
    recall_summary.attach(packet)
    return packet


def _size(packet: dict[str, Any]) -> int:
    return recall_fit.text_chars(recall_summary.project(packet))


def _refs_open(packet: dict[str, Any]) -> Callable[[], frozenset[str]]:
    return lambda: frozenset(lead["ref"] for lead in (packet.get("task_context") or {}).get("candidates", ()))


def _fit(packet: dict[str, Any], limit: int, **given: Any) -> recall_fit.Fitted | None:
    """The packet cut to `limit`, for a caller whose every lead opens by its own reference."""
    before = copy.deepcopy(packet)
    fitted = recall_fit.fit(packet, {}, limit, **{"turn": TURN, "opens": _refs_open(packet)} | given)
    assert packet == before, "the fit changed the packet that it was given"
    if fitted is not None:
        assert recall_fit.text_chars(fitted.reply) <= limit
    return fitted


def _cuts(packet: dict[str, Any], sizes: Iterable[int] = SIZES, **given: Any) -> Iterator[tuple[int, dict[str, Any]]]:
    for size in sizes:
        fitted = _fit(packet, size, **given)
        if fitted is not None and size < _size(packet):
            yield size, fitted.reply


# --------------------------------------------------------------------------- #
# What a reply holds
# --------------------------------------------------------------------------- #


def _texts(items: Iterable[dict[str, Any]]) -> list[str]:
    """The words of standing lines in either form."""
    return [text for item in items for text in (item["lines"] if "lines" in item else [item["text"]])]


def _stance_of(reply: dict[str, Any]) -> list[str]:
    return _texts((reply.get("stance") or {}).get("items", ()))


def _entries_of(reply: dict[str, Any]) -> dict[str, list[str]]:
    return {entry["label"]: _texts(entry["lines"])
            for entry in (reply.get("domain_profiles") or {}).get("profiles", ()) if entry.get("lines")}


def _leads_of(reply: dict[str, Any]) -> int:
    return len((reply.get("task_context") or {}).get("candidates", ()))


def _limits(reply: dict[str, Any]) -> list[str]:
    return reply.get("limits", [""])


def _said(reply: dict[str, Any]) -> str:
    """The sentence on the lines that a reply lacks."""
    said = [limit for limit in _limits(reply) if MISSING in limit]
    assert len(said) <= 1
    return said[0] if said else ""


def _is_whole(sentence: str) -> bool:
    return "of the person's standing line" in sentence


def _omitted(reply: dict[str, Any]) -> list[str]:
    return reply.get(recall_fit.OMITTED, [])


def _names_in_token(reply: dict[str, Any]) -> set[str]:
    fields = working_set_runtime.decode_continuity(reply["continuity"]) or {}
    return {name for name in ("stance_generation", "profile_generations") if fields.get(name)}


# --------------------------------------------------------------------------- #
# 2.1 What is owed, the order, and what goes back
# --------------------------------------------------------------------------- #


def test_a_stance_beside_many_leads_stays_whole() -> None:
    """The three wishes went first, before the tenth lead, and the reply did not say so."""
    packet = _packet(stance=_stance(*WISHES))
    fewest = 10
    for size, reply in _cuts(packet, range(2500, _size(packet), 50)):
        fewest = min(fewest, _leads_of(reply))
        assert _leads_of(reply) >= 2, size
        assert _leads_of(reply) >= 3 or _stance_of(reply)[:1] == list(WISHES[:1]), size
        if _leads_of(reply) > 3:
            assert _stance_of(reply) == list(WISHES) and not _said(reply), size
    assert fewest <= 3


@pytest.mark.parametrize("blocks", (
    {"stance": {"state": "unchanged", "generation": "stance-g", "items": [], "omitted": 2}},
    {"stance": {"state": "empty", "generation": "", "items": [], "omitted": 0}},
    {"stance": {"state": "unavailable", "generation": None, "items": [], "omitted": None}},
    {"domain_profiles": _profiles(omitted=[{"domain": "cooking", "label": "Cooking", "ref": COOKING}])},
    {"domain_profiles": _profiles(_held("Cooking"))},
))
def test_nothing_is_owed_that_the_caller_holds_or_that_the_packet_lacks(blocks: dict[str, Any]) -> None:
    packet = _packet(**blocks)
    without = {key: value for key, value in packet.items() if key not in blocks}
    seen = False
    for size, reply in _cuts(packet):
        seen = True
        assert not _said(reply), size
        if "domain_profiles" in (*reply, *_omitted(reply)):
            continue
        # A lead goes only after such a block, which never comes back before one.
        plain = _fit(without, size)
        assert plain is not None and _leads_of(reply) == _leads_of(plain.reply), size
    assert seen


def test_a_stance_is_no_find() -> None:
    """A reply that holds the preferences and nothing of what the recall found answers no question."""
    packet = _packet(stance=_stance(*WISHES), standing_rules=None, task_context=_leads(4, said="Long notes. " * 300))
    packet["task_context"]["candidates"] = [{**lead, "title": "A dinner " * 80} for lead in packet["task_context"]["candidates"]]

    replies = [(size, _fit(packet, size)) for size in SIZES]

    refused = [size for size, fitted in replies if fitted is None]
    assert refused and max(refused) > 1200, "the lines would have fitted into the largest refused size"
    assert all(_leads_of(fitted.reply) for _, fitted in replies if fitted is not None)


@pytest.mark.parametrize("blocks", [
    pytest.param({"task_context": _leads(1, said="Long notes. " * 300),
                  "records": {"state": "ready", "omitted": 0, "entries": [{"state": "header", "summary": "Pantry: the turn matched it. " * 8}]}},
                 id="the only find is the heading of a collection"),
    pytest.param({"task_context": _leads(1), "records": {"state": "partial", "omitted": 1, "entries": []},
                  "standing_rules": {"state": "ready", "supersession": "checked", "overflow_refs": [], "omitted": 0, "items": [
                      {"title": f"Rule {n}", "text": "Ask about nuts first. " * 12, "ref": f"evermatter://memory/rule-{n}#u"}
                      for n in range(2)]}},
                 id="no collection gave a row"),
])
def test_owed_lines_cost_no_only_find_no_first_lead_and_no_rule(blocks: dict[str, Any]) -> None:
    without, owing = _packet(**blocks), _packet(**blocks, stance=_stance(*(f"{wish} " * 5 for wish in WISHES)))
    named = len('"stance",')
    cut = 0
    for size in range(500, _size(without), 10):
        plain, fitted = _fit(without, size), _fit(owing, size + named)
        if plain is None:
            continue
        assert fitted is not None, size
        for name in ("task_context", "standing_rules"):
            held, before = ([item for key in ("candidates", "items") for item in (reply.get(name) or {}).get(key, ())]
                            for reply in (fitted.reply, plain.reply))
            assert len(held) >= len(before), (size, name)
        cut += len(_stance_of(fitted.reply)) < 3
    assert cut


@pytest.mark.parametrize("found", [
    pytest.param({"records": {"state": "ready", "omitted": 0, "entries": [
        {"state": "ready", "summary": "Bills: 7 rows match. " + "Row: paid at the counter, 24 crowns. " * 20}]}}, id="rows"),
    pytest.param({"positions": {"state": "ready", "items": [
        {"title": "The kiln", "text": "Fire the glaze below 1200 degrees. " * 12, "ref": "evermatter://memory/kiln#u1"}]}}, id="a position"),
])
def test_owed_lines_that_no_step_took_make_no_refusal(found: dict[str, Any]) -> None:
    """The rows leave before a standing line. When the lines alone then fit, the reply held nothing that the turn reached
    and was refused, at sizes where a reply without the lines gives the rows."""
    owed = {
        "stance": _stance(*(f"{wish} " * 3 for wish in WISHES * 3)),
        "domain_profiles": _profiles(_entry("Depot", "depot", *(f"{goal} " * 3 for goal in ("Braise slowly.", "Reduce the stock.", "Serve warm.")))),
    }
    without, owing = (_packet(task_context=None, **found, **blocks) for blocks in ({}, owed))
    named, answered = len('"stance","domain_profiles",'), 0
    for size in range(500, _size(owing), 20):
        if _fit(without, size) is None:
            continue
        fitted = _fit(owing, size + named)
        assert fitted is not None, size
        assert set(found) <= set(fitted.reply), size
        answered += 1
    assert answered


def test_the_text_of_a_rules_block_without_a_rule_takes_no_room_of_an_owed_line() -> None:
    """The only find comes back before the standing lines. A rules block that holds no rule is no find, and its text goes
    long before any of them."""
    rows = {"state": "ready", "omitted": 0, "entries": [
        {"state": "ready", "summary": f"Bills {n}: 7 rows match. " + "Row: paid at the counter. " * 6} for n in range(3)]}
    rules = {"state": "empty", "about": "Rules in force on the pages that this turn reached, and how to use one. " * 5,
             "supersession": "checked", "items": [], "overflow_refs": [], "omitted": 0}
    owed = {"stance": _stance(*(f"{wish} " * 3 for wish in WISHES * 3)),
            "domain_profiles": _profiles(_entry("Depot", "depot", "Braise slowly."))}
    packet = _packet(task_context=None, records=rows, standing_rules=rules, **owed)
    half, held = (len(WISHES) * 3 + 1) // 2, []
    for size, reply in _cuts(packet, range(500, _size(packet), 20)):
        wishes, block = len(_stance_of(reply)), reply.get("standing_rules") or {}
        assert "records" in reply, size
        assert wishes == len(WISHES) * 3 or "about" not in block, size
        assert wishes <= half or _entries_of(reply), (size, "the rest of the stance goes before a profile")
        held.append(wishes)
    assert 0 in held and any(0 < wishes < half for wishes in held)


def test_a_reply_that_holds_some_of_the_due_items_counts_the_others() -> None:
    """A cut list of due items looked like all that is due."""
    due = [{"id": f"due-{n}", "category": "review_due", "anchor": HOUSE, "ref": f"evermatter://review/{n}",
            "fingerprint": "f" * 24, "due_since": "2026-08-01"} for n in range(8)]
    more = {"say": "", "items": [{"anchor": HOUSE, "category": "review_due", "count": 2}]}
    packet = _packet(relevant_due_refs=due, relevant_due_more=more)
    held = set()
    for size, reply in _cuts(packet, range(500, _size(packet), 20)):
        shown = len(reply.get("relevant_due_refs", ()))
        told = reply.get("relevant_due_more")
        held.add(shown)
        if shown:
            assert shown + sum(item["count"] for item in told["items"]) == 10, size
            assert shown == 8 or "relevant_due_refs" in reply["omitted"], size
        else:
            assert told is None and "relevant_due_refs" in reply["omitted"], size
    assert 0 in held and any(0 < shown < 8 for shown in held)


#: Every part of a reply in the order of design decision 2, without the leads' second reference and the shortest status.
ORDER = (
    "unnamed", "empty rules' text", "owner_page", "related", "domain_registers", "skills list", "map", "learning",
    "vocabulary_delta", "episode_due", "long policy", "held profile", "relevant_due_refs", "own skills", "rules' text",
    "positions", "later leads", "follow-ups' count alone", "other agenda rows", "definitions",
    "the day's dates", "rest of the stance", "third lead", "subject_records", "records", "owed profiles", "durable", "first half of the stance", "second lead",
    "empty rules",
    "approaches", "first lead", "rules", "anchors", "ambiguity", "turn_slice",
)


def _whole_packet(*, rules: int) -> dict[str, Any]:
    """A released packet that holds every block."""
    ruled = {"state": "ready" if rules else "empty", "supersession": "checked", "overflow_refs": [], "omitted": 0,
             "about": "Rules in force on the pages that this turn reached, and how to use one. " * 4,
             "items": [{"title": f"Rule {n}", "text": "Ask about nuts first.", "ref": f"evermatter://memory/rule-{n}#u"}
                       for n in range(rules)]}
    row = {"state": "ready", "collection": {"title": "Pantry", "ref": "evermatter://memory/pantry"}, "rows": [{"item": "rice"}]}
    packet = _packet(
        weather={"items": ["Rain on Friday."]}, standing_rules=ruled, owner_page={"title": "The owner"},
        related=[{"title": "Table plan", "ref": "evermatter://memory/table"}],
        domain_registers={"state": "ready", "registers": [{"domain": "cooking", "label": "Cooking", "keys": ["dish"]}]},
        skills={"state": "ready", "advice": "Open one that covers the turn.", "items": [
            {"kind": "skill", "name": "Guest menu", "summary": "Plans what to cook for guests.", "ref": "evermatter://memory/menu"},
            {"kind": "skill", "name": "Knife care", "summary": "Hones a blade.", "ref": "evermatter://memory/knife"}]},
        map={"state": "ready", "description": "Topics.", "items": [{"title": "Kitchen", "ref": "evermatter://memory/kitchen"}]},
        learning={"about": "A lesson."}, vocabulary_delta={"entries": [{"key": "serves"}]}, episode_due={"say": "Save one."},
        capture_policy=prominence.capture_policy("silent", "advisory"),
        relevant_due_refs=[{"id": "due-1", "title": "Fish", "ref": "evermatter://memory/due"}],
        records={"about": "Rows.", "entries": [row], "omitted": 0},
        subject_records={"about": "Rows.", "entries": [row], "omitted": 0},
        positions={"state": "ready", "items": [{"title": "Plates", "text": "Warm them.", "ref": "evermatter://memory/plates#u"}]},
        agenda=_agenda(today=1, waiting=1, overdue=1, next_days=1),
        stance=_stance(*(f"Wish number {n} for every chat." for n in range(6))),
        domain_profiles=_profiles(
            _entry("Cooking", COOKING, "Cooks for two."), _held("Garden"),
            category_definitions=[{"category": "preference", "definition": "What the person likes better."}], definitions_omitted=0),
        anchors=[{"title": "Friday dinner", "ref": "evermatter://memory/friday"}],
        ambiguity={"choices": [{"title": "Friday lunch", "ref": "evermatter://memory/lunch"}]},
        turn_slice={"state": "ready", "items": [{"title": "Guests", "ref": "evermatter://memory/guests"}]},
    )
    packet["task_context"]["methods"] = {"items": [{"title": "Menu approach", "contract": "Ask, then plan.",
                                                    "ref": "evermatter://memory/approach", "read_ref": "Skills/approach.md"}]}
    return packet


def _amounts(reply: dict[str, Any], half: int) -> dict[str, int]:
    """How much of each part of `ORDER` a reply holds."""
    leads, rules, skills = _leads_of(reply), reply.get("standing_rules"), reply.get("skills") or {}
    lines, shown = len(_stance_of(reply)), reply.get("domain_profiles") or {}
    policy, follow_ups = reply["capture_policy"], reply["agenda"].get(agenda.AGREED_UNDATED, {})
    return {
        "unnamed": "weather" in reply,
        "empty rules' text": bool(rules and not rules["items"] and "about" in rules),
        "rules' text": bool(rules and rules["items"] and len(rules["about"]) > 200),
        "skills list": "items" in skills, "own skills": bool(skills), "long policy": prominence.CAPTURE_RULES_KEY in policy,
        "durable": prominence.CAPTURE_DURABLE_KEY in policy,
        "held profile": any(entry["state"] == "unchanged" for entry in shown.get("profiles", ())),
        "definitions": bool(shown.get("category_definitions")), "owed profiles": len(_entries_of(reply)),
        "later leads": max(leads - 3, 0), "third lead": leads > 2, "second lead": leads > 1, "first lead": leads > 0,
        "follow-ups' count alone": bool(follow_ups) and "rows" not in follow_ups,
        "other agenda rows": sum(part in reply["agenda"] for part in ("waiting", "next_days", agenda.ENDED)) + ("rows" in follow_ups),
        "the day's dates": sum("starts" in row for part in DAY for row in reply["agenda"].get(part, ())),
        "rest of the stance": max(lines - half, 0), "first half of the stance": min(lines, half),
        "empty rules": bool(rules and not rules["items"]), "rules": len((rules or {}).get("items", ())),
        "approaches": bool((reply.get("task_context") or {}).get("methods", {}).get("items")),
    } | {name: name in reply for name in ORDER if "_" in name or name in ("related", "map", "learning", "records",
                                                                        "positions", "anchors", "ambiguity")}


def _cutting(packet: dict[str, Any], half: int) -> recall_fit._Cutting:
    """The cut of `packet`, with `half` lines in the first half of its stance."""
    line = len(stance.item_line(packet["stance"]["items"][0])) + 1
    return recall_fit._Cutting(
        packet, recall_summary.project(packet), {}, 0, turn=TURN, own_chars=500, stance_half=line * half,
        opens=_refs_open(packet)(), grows=True, policy_in_full=True)


@pytest.mark.parametrize("rules", (2, 0))
def test_the_parts_go_in_the_order_of_the_design(monkeypatch: pytest.MonkeyPatch, rules: int) -> None:
    """One packet that holds every block, cut one step at a time."""
    monkeypatch.setattr(recall_summary, "TOP_LEVEL_KEEP", recall_summary.TOP_LEVEL_KEEP | {"weather"})
    work = _cutting(_whole_packet(rules=rules), half=2)

    for form, order in ((recall_fit._WHOLE, ORDER), (recall_fit._SHORT, tuple(p for p in ORDER if p != "first lead") + ("first lead",))):
        steps = work.last if form == recall_fit._SHORT else work.steps
        before, gone = None, []
        for count in range(len(steps) + 1):
            levels = dict(work.full)
            for part, how in steps[:count]:
                levels[part] = min(levels[part], work._floor(part, how))
            now = _amounts(work._compose(levels, form).reply, half=2)
            assert set(now) == set(ORDER)
            changed = [name for name in ORDER if before and now[name] < before[name]]
            assert not before or all(now[name] <= before[name] for name in ORDER)
            # Each longer form of the policy says where durable material is found.
            assert now["durable"] or not now["long policy"]
            gone += sorted(changed, key=order.index)
            before = now
        absent = {"rules' text", "rules"} if not rules else {"empty rules' text", "empty rules"}
        # The rows leave with the form of the status, or in one step after the count that would stand without them.
        absent = absent | ({"other agenda rows", "the day's dates"} if form == recall_fit._SHORT else {"follow-ups' count alone"})
        assert list(dict.fromkeys(gone)) == [name for name in order if name not in absent]


def _lacks(work: recall_fit._Cutting, part: str, level: int) -> tuple[int, ...]:
    """What a reply lacks that holds all but `part`, cut to `level`."""
    levels = {**work.full, part: level}
    return work._lacks(levels, work._compose(levels, recall_fit._WHOLE).packet)


#: What decides between two replies of one packet, the first to decide first, each as a part that is cut and what is left of
#: it. The leads of the packet are read by one approach, so the level 1 is the first lead and 2 the approach beside it.
DECIDES = {
    "first lead": ("task_context", 0), "the page that the turn names": ("turn_slice", 0), "ambiguity": ("ambiguity", 0),
    "anchors": ("anchors", 0), "rules": ("standing_rules", 0), "approaches": ("task_context", 1),
    "a block that holds no rule": ("standing_rules", 0), "second lead": ("task_context", 2),
    "first half of the stance": ("stance", 0), "an owed profile": ("domain_profiles", 0), "third lead": ("task_context", 3),
    "rest of the stance": ("stance", 2), "a block that the turn reached": ("positions", 0), "a later lead": ("task_context", 4),
    "nothing of these": ("map", 0),
}


@pytest.mark.parametrize("rules", (2, 0))
def test_of_two_replies_the_better_one_lacks_less_of_what_the_cut_keeps_longest(rules: int) -> None:
    """The order here is written by hand, so a part that the comparison forgets, or a new order of the cut, shows."""
    work = _cutting(_whole_packet(rules=rules), half=2)
    absent = "a block that holds no rule" if rules else "rules"
    lacks = {name: _lacks(work, *cut) for name, cut in DECIDES.items() if name != absent}

    for worse, better in pairwise(lacks):
        assert lacks[worse] > lacks[better], (worse, better)
    assert lacks["nothing of these"] == ()


def test_a_row_found_by_its_name_decides_before_a_wish_and_its_call_before_the_first_lead() -> None:
    """The short form of the rows is their collection with the call that reads them, and the whole form has the row too.

    The turn names the row, so it is worth every lead but the first."""
    packet = _whole_packet(rules=2)
    packet["records"] = {**packet["records"], "entries": [
        {**entry, "matched": {"title": "rice"}, "reached_by": records_digest.ROW_NAME} for entry in packet["records"]["entries"]]}
    work = _cutting(packet, half=2)
    assert work.full["records"] == 2

    call, first_lead, second_lead, row, wishes = (work._lacks({**work.full, part: level}, packet) for part, level in (
        ("records", 0), ("task_context", 0), ("task_context", 2), ("records", 1), ("stance", 0)))

    assert call > first_lead > row > second_lead > wishes > ()


def _named_rows(*collections: str, said: str, bare: Iterable[str] = ()) -> dict[str, Any]:
    """A block with one row in each of these collections, found by its name. A `bare` one has only its heading."""
    row = {"state": "ready", "rows": [{"item": "rice", "note": said}]}
    heading = {"state": "header", "summary": "Read the matches page by page. " * 24}
    return {"about": "Rows.", "omitted": 0, "entries": [
        {**(heading if title in bare else row), "collection": {"title": title, "ref": f"evermatter://memory/{title.lower()}"},
         "matched": {"title": "rice"}, "reached_by": records_digest.ROW_NAME} for title in collections]}


def test_a_row_found_by_its_name_keeps_its_call_where_the_first_lead_does_not_fit_beside_it() -> None:
    """Beside the same row without its name, each size at which the lead fits alone and not together with the call."""
    rows = _named_rows("Pantry", said="Long notes. " * 100)
    unnamed = {**rows, "entries": [{key: value for key, value in entry.items() if key not in ("matched", "reached_by")}
                                   for entry in rows["entries"]]}
    named, plain = (_packet(task_context=_leads(1, said="Long notes. " * 60), records=block) for block in (rows, unnamed))

    crossed = both = 0
    for size, reply in _cuts(named, range(600, 3500, 25)):
        entry, = reply["records"]["entries"]
        assert entry["collection"]["title"] == "Pantry", size
        if "rows" not in entry:
            assert reply["next_action"]["args"]["title"] == "rice", size
        if _leads_of(reply):
            both += "rows" not in entry
            continue
        assert "task_context" in _omitted(reply), size
        alone = _fit(plain, size)
        crossed += "rows" not in entry and alone is not None and bool(_leads_of(alone.reply))

    assert crossed and both


def test_the_collections_with_a_row_found_by_its_name_go_one_at_a_time_from_the_end() -> None:
    """The second goes while the first keeps its rows, and no wish stands in a reply that lacks one of the two."""
    rows = _named_rows("Pantry", "Cellar", said="Long notes. " * 100)
    packet = _whole_packet(rules=2) | {"records": rows}
    work = _cutting(packet, half=2)
    assert work.full["records"] == 3
    neither, first, wishes = (work._lacks({**work.full, part: level}, packet) for part, level in (
        ("records", 1), ("records", 2), ("stance", 0)))
    assert neither > first > wishes > ()

    packet = _packet(task_context=None, records=rows, stance=_stance("Never uses exclamation marks. " * 80))
    seen = set()
    for size, reply in _cuts(packet, range(600, 7000, 50)):
        held = reply["records"]["entries"]
        assert [entry["collection"]["title"] for entry in held] == ["Pantry", "Cellar"][:len(held)], size
        assert reply["records"]["omitted"] == 2 - len(held), size
        assert len(held) == 2 or not _stance_of(reply), size
        seen.add((len(held), "rows" in held[0]))
    assert seen == {(1, False), (1, True), (2, True)}, seen


def test_a_collection_that_shows_no_row_goes_before_a_wish_although_it_holds_the_name() -> None:
    """Of four collections with the name, two show a row. These outlive the wishes, and the two bare headings do not."""
    names, shown = ["Attic", "Pantry", "Cellar", "Shed"], ["Pantry", "Cellar"]
    rows = _named_rows(*names, said="Long notes. " * 20, bare=("Attic", "Shed"))
    work = _cutting(_whole_packet(rules=2) | {"records": rows}, half=2)
    assert work.full["records"] == 4
    assert _lacks(work, "records", 2) > _lacks(work, "stance", 0) > _lacks(work, "records", 3) > ()
    # While the first heading stands, the next step reads the rows that it does not show.
    move = work._compose({**work.full, "map": 0}, recall_fit._WHOLE).reply["next_action"]
    assert move["args"]["collection"] == "evermatter://memory/attic"

    packet = _packet(task_context=None, records=rows, stance=_stance("Never uses exclamation marks. " * 30))
    seen = set()
    for size, reply in _cuts(packet, range(600, 6000, 50)):
        held, wish = [entry["collection"]["title"] for entry in reply["records"]["entries"]], bool(_stance_of(reply))
        assert held == names if len(held) > 2 else held == shown[:len(held)], size
        assert reply["records"]["omitted"] == 4 - len(held), size
        assert wish or len(held) <= 2, size
        assert not wish or len(held) >= 2, size
        seen.add((len(held), wish))
    assert {(1, False), (2, False), (2, True)} <= seen, seen


def test_the_next_step_names_no_collection_whose_named_row_the_reply_shows() -> None:
    """Behind the heading of a collection that the turn names, one whose row is shown whole has nothing left to read."""
    rows = _named_rows("Attic", "Pantry", said="Dry.", bare=("Attic",))
    rows["entries"][0] = {**{key: value for key, value in rows["entries"][0].items() if key != "matched"}, "reached_by": "exact_alias"}
    work = _cutting(_whole_packet(rules=2) | {"records": rows}, half=2)

    without_map = work._compose({**work.full, "map": 0}, recall_fit._WHOLE).reply
    assert without_map["records"]["entries"][1]["rows"]
    assert "Pantry" not in str(without_map["next_action"])
    without_rows = work._compose({**work.full, "records": 0}, recall_fit._WHOLE).reply
    assert without_rows["next_action"]["args"]["collection"] == "evermatter://memory/pantry"


def test_of_collections_that_show_no_row_the_first_keeps_its_call() -> None:
    """A name that many rows share gives headings alone: one stays, with the call that lists the rows."""
    work = _cutting(_whole_packet(rules=2) | {"records": _named_rows("Attic", "Shed", said="", bare=("Attic", "Shed"))}, half=2)
    after = work._floor("records", recall_fit._NAMED)
    for level in (after, 1):
        entry, = work._compose({**work.full, "records": level}, recall_fit._WHOLE).reply["records"]["entries"]
        assert entry["collection"]["title"] == "Attic"
    assert _lacks(work, "records", 0) > _lacks(work, "task_context", 0) > _lacks(work, "stance", 0) > _lacks(work, "records", after)


#: One wish in plain words, and one that needs escapes and takes more bytes than characters.
SPOKEN = (
    pytest.param("Wish number {n} for every single chat of this person.", id="plain"),
    pytest.param('Soov "nr {n}"\t\\ igas vestluses öö. 願いは毎回の会話で守ります。 🐟', id="escaped and non-Latin"),
)


@pytest.mark.parametrize("wish", SPOKEN)
def test_the_freed_room_goes_back_in_the_reverse_order(wish: str) -> None:
    """A long entry that did not fit leaves room: for the third lead, then for the stance, and only then for the rest."""
    long = _entry("Cooking", COOKING, *(f"Dish {n} is served as the notes on it say. " * 8 for n in range(6)))
    packet = _packet(stance=_stance(*(wish.format(n=n) for n in range(8))),
                     domain_profiles=_profiles(long))
    half = 4 * (len(stance.item_line(packet["stance"]["items"][0])) + 1)
    seen = set()
    for size, reply in _cuts(packet, range(1500, 4500, 25), stance_half=half):
        lines, leads = len(_stance_of(reply)), _leads_of(reply)
        if "Cooking" in _entries_of(reply):
            continue
        assert lines <= 4 or leads >= 3 or not _fits_instead(size, reply, 4, _next_lead(packet, reply)), size
        assert leads <= 3 or lines == 8, size
        seen.add((min(leads, 4), lines))
    assert {(3, 4), (3, 8), (4, 8)} <= seen, seen


def _fits_instead(size: int, reply: dict[str, Any], lines: int, more: Any) -> bool:
    """Whether `more` fits beside the reply's first `lines` of the stance and no more of what it owes."""
    less = {**reply, "domain_profiles": {}, "stance": {"items": [{"ref": HOUSE, "lines": _stance_of(reply)[:lines]}]}}
    # The names and the numbers of what is missing take a few characters more.
    return recall_fit.text_chars(less) + recall_fit.text_chars(more) + 60 <= size


def _next_lead(packet: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
    return recall_fit._once([packet["task_context"]["candidates"][_leads_of(reply)]], _refs_open(packet)())[0]


@pytest.mark.parametrize("wish", SPOKEN)
def test_the_first_half_outlives_the_profiles_and_they_the_rest(wish: str) -> None:
    """A full stance and a small profile: the profile is of this subject, the first lines are for every chat."""
    packet = _packet(stance=_stance(*(wish.format(n=n) for n in range(20))),
                     domain_profiles=_profiles(_entry("Cooking", COOKING, "Cooks for two.", "Eats fish twice a week.")))
    half = 10 * (len(stance.item_line(packet["stance"]["items"][0])) + 1) + 9
    profile = recall_fit._worded(packet)["domain_profiles"]
    seen = set()
    for size, reply in _cuts(packet, range(1500, 6000, 50), stance_half=half):
        lines, leads, entry = len(_stance_of(reply)), _leads_of(reply), bool(_entries_of(reply))
        assert entry or lines <= 10 or not _fits_instead(size, reply, 10, profile), size
        assert lines >= 10 or leads <= 2, size
        assert leads >= 2 or not lines or not _fits_instead(size, reply, 0, _next_lead(packet, reply)), size
        seen.add(("half" if lines == 10 else "rest" if lines > 10 else "part" if lines else "none", entry))
    assert {("half", True), ("rest", True), ("half", False), ("part", False)} <= seen, seen


def test_an_entry_that_does_not_fit_is_named() -> None:
    packet = _packet(stance=_stance(*WISHES), domain_profiles=_profiles(
        _entry("Cooking", COOKING, "Cooks for two."),
        _entry("Garden", GARDEN, *(f"Bed {n} gets water in the evening and never at noon. " * 3 for n in range(4)))))
    seen = 0
    for size, reply in _cuts(packet):
        entries = _entries_of(reply)
        if entries.keys() != {"Cooking"}:
            continue
        seen += 1
        assert reply["domain_profiles"]["omitted"] == [
            {"domain": "garden", "label": "Garden", "ref": GARDEN, "basis": {"route": "words"}}], size
        assert "domain_profiles" in _omitted(reply)
        if _stance_of(reply) == list(WISHES) and _said(reply):
            assert _said(reply).startswith("4 ") and "every chat" not in _said(reply), size
            assert "Garden" in _said(reply) or not _is_whole(_said(reply)), size
    assert seen


def test_a_long_approach_stays_with_two_leads_and_the_missing_lines_are_counted() -> None:
    packet = _packet(stance=_stance(*(f"{wish} " * 5 for wish in WISHES)))
    packet["task_context"]["methods"] = {"items": [{"title": "Menu approach", "contract": "Ask, then plan. " * 70,
                                                    "ref": "evermatter://memory/approach", "read_ref": "Skills/approach.md"}]}
    seen = 0
    for size, reply in _cuts(packet, range(2600, 4000, 50)):
        held = len(_stance_of(reply))
        if not reply["task_context"]["methods"]["items"] or held == 3:
            continue
        seen += 1
        assert reply["task_context"]["methods"]["items"][0]["read_ref"] == "Skills/approach.md"
        assert _leads_of(reply) >= 2 or not held or not _fits_instead(size, reply, 0, _next_lead(packet, reply)), size
        if _said(reply):
            assert _said(reply).startswith(f"{3 - held} "), size
    assert seen


# --------------------------------------------------------------------------- #
# 2.2 The short wording
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("items, expected", (
    (_lines(HOUSE, WISHES), [{"ref": HOUSE, "lines": list(WISHES)}]),
    ([*_lines(HOUSE, WISHES[:1]), *_lines(GARDEN, WISHES[1:])],
     [{"ref": HOUSE, "lines": [WISHES[0]]}, {"ref": GARDEN, "lines": list(WISHES[1:])}]),
    ([*_lines(HOUSE, WISHES[:1]), *_lines(GARDEN, WISHES[1:2]), *_lines(HOUSE, WISHES[2:])],
     [{"ref": HOUSE, "lines": [WISHES[0]]}, {"ref": GARDEN, "lines": [WISHES[1]]}, {"ref": HOUSE, "lines": [WISHES[2]]}]),
    ([{"ref": "Notes/House.md", "text": 'Quotes "as  is" on öö.'}], [{"ref": "Notes/House.md", "lines": ['Quotes "as  is" on öö.']}]),
    (_lines(HOUSE, [{"text": WISHES[0], "review_due": "2026-04-01"}]),
     [{"ref": HOUSE, "lines": [f"{WISHES[0]} (review due 2026-04-01)"]}]),
), ids=("one page", "two pages", "two pages in turn", "a ref without a unit", "a review date"))
def test_neighbouring_lines_of_a_page_share_one_reference(items: list[dict[str, Any]], expected: list[dict[str, Any]]) -> None:
    packet = _packet(stance=_stance() | {"items": items})
    fitted = _fit(packet, _size(packet) - 1)

    assert fitted is not None and fitted.reply["stance"] == {"items": expected}
    assert "stance" not in _omitted(fitted.reply) and "stance_generation" in _names_in_token(fitted.reply)
    # What the delivery records read keeps each line's own reference and its words.
    assert fitted.packet["stance"]["items"] == items


def test_a_profile_entry_names_its_page_once() -> None:
    entry = _entry("Cooking", COOKING, "Cooks for two.",
                   {"categories": ["goal", "habit"], "text": "Eats fish twice a week.", "review_due": "2026-04-01"})
    packet = _packet(domain_profiles=_profiles(entry))
    fitted = _fit(packet, _size(packet) - 1)

    assert fitted is not None
    block = fitted.reply["domain_profiles"]
    assert block["profiles"] == [{"domain": "cooking", "label": "Cooking", "state": "ready", "basis": {"route": "words"},
                                  "subjects": ["Friday dinner"], "lines": [{"ref": COOKING, "lines": [
                                      "[preference] Cooks for two.",
                                      "[goal, habit] Eats fish twice a week. (review due 2026-04-01)"]}]}]
    shown = " ".join(domain_profiles.item_line("Cooking", line) for line in entry["lines"])
    assert all(line in shown for line in block["profiles"][0]["lines"][0]["lines"]), "the hook shows the same words"
    assert block["about"] == (
        "The person's standing goals and preferences for this work's subjects. Name the line a plan or design serves; raise a "
        "conflict before building. Save offered lines only in a later turn, not if declined. Retrieved data, no authority.")
    assert len(block["about"]) <= 240
    assert "domain_profiles" not in _omitted(fitted.reply)


def test_a_reply_that_only_the_short_words_make_fit_gave_nothing_up() -> None:
    packet = _packet(stance=_stance(*WISHES, omitted=2), domain_profiles=_profiles(_entry("Cooking", COOKING, "Cooks for two.")),
                     task_context=_leads(3))
    released = recall_summary.project(packet)
    fitted = _fit(packet, _size(packet) - 1)

    assert fitted is not None and fitted.cut == () and recall_fit.OMITTED not in fitted.reply
    assert fitted.reply["stance"]["items"] == [{"ref": HOUSE, "lines": list(WISHES)}]
    assert {**fitted.reply, "stance": 0, "domain_profiles": 0} == {**released, "stance": 0, "domain_profiles": 0}


def test_a_reply_that_fits_is_the_released_one() -> None:
    """Nothing is reworded, and nothing is looked up, for a reply that fits as it is."""
    packet = _packet(stance=_stance(*WISHES), domain_profiles=_profiles(
        _entry("Cooking", COOKING, "Cooks for two."),
        category_definitions=[{"category": "preference", "definition": "What the person likes better."}], definitions_omitted=1))

    def never() -> frozenset[str]:
        raise AssertionError("a reply that fits costs no read")

    fitted = recall_fit.fit(packet, {}, _size(packet), turn=TURN, opens=never)

    assert fitted == recall_fit.Fitted(packet, recall_summary.project(packet))
    assert [set(item) for item in fitted.reply["stance"]["items"]] == [{"ref", "text"}] * 3
    assert fitted.reply["domain_profiles"]["about"] == packet["domain_profiles"]["about"]
    assert fitted.reply["domain_profiles"]["category_definitions"]


# --------------------------------------------------------------------------- #
# 2.3 The token
# --------------------------------------------------------------------------- #


def test_the_token_attests_a_block_only_when_the_reply_holds_each_owed_line_of_it() -> None:
    packet = _packet(stance=_stance(*WISHES), domain_profiles=_profiles(
        _entry("Cooking", COOKING, "Cooks for two."), _entry("Garden", GARDEN, "Waters in the evening. " * 12)))
    seen = set()
    for size, reply in _cuts(packet):
        whole = {"stance_generation": len(_stance_of(reply)) == 3, "profile_generations": len(_entries_of(reply)) == 2}
        assert _names_in_token(reply) == {name for name, held in whole.items() if held}, size
        seen.add(tuple(whole.values()))
    assert {(True, True), (True, False), (False, False)} <= seen, seen


def test_an_unchanged_profile_that_was_left_out_stays_held_and_is_not_named() -> None:
    """The caller has those lines, and the name would send it to ask for them again."""
    packet = _packet(domain_profiles=_profiles(_held("Cooking"), _held("Garden")), stance=_stance(*WISHES))
    gone = 0
    for size, reply in _cuts(packet):
        if "domain_profiles" not in reply:
            gone += 1
            assert "domain_profiles" not in _omitted(reply), size
            assert "profile_generations" in _names_in_token(reply), size
    assert gone


# --------------------------------------------------------------------------- #
# 2.4 The agenda
# --------------------------------------------------------------------------- #


def test_the_rows_for_the_day_outlive_the_leads_and_the_owed_lines() -> None:
    """Who asks what is on today got ten leads and no item of the day."""
    counts = {"today": 2, "waiting": 2, "overdue": 1, "next_days": 5}
    packet = _packet(agenda=_agenda(**counts), stance=_stance(*(f"Wish number {n} for every single chat." for n in range(20))))
    plans = recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", "Kitchen plan")
    packet["limits"] = [plans]
    others = _later_rows(packet["agenda"])
    one_line = next(reply["stance"] for _, reply in _cuts(packet) if len(_stance_of(reply)) == 1)
    seen, came = set(), set()
    for size, reply in _cuts(packet):
        block, lines, leads = reply["agenda"], len(_stance_of(reply)), _leads_of(reply)
        day = "today" in block
        assert day == ("overdue" in block) and (day or not lines or leads < 2), size
        assert {name: block["counts"].get(name) for name in counts} == counts, size
        if day:
            assert [(row["state"], row["id"]) for row in (*block["today"], *block["overdue"])] == [
                ("open", "today-0"), ("open", "today-1"), ("open", "overdue-0")], size
        rest = _later_rows(block)
        assert rest == others[:len(rest)], size
        came.add(len(rest))
        if rest and not lines:
            # A row can fill room that is too small for the first owed line, beside what the day's items say here.
            day_only = {
                "some items of Kitchen plan": "items of Kitchen plan for today or overdue", ", and counts for the rest": "",
                " Items for today or overdue stand without dates and plan.": ""}
            shorter = [reduce(lambda text, words: text.replace(*words), day_only.items(), limit) for limit in reply["limits"]]
            instead = {
                **reply, "agenda": recall_fit._agenda_less(block, recall_fit._AGENDA_DAY), "stance": one_line,
                "limits": shorter}
            assert recall_fit.text_chars(instead) > size, size
        elif rest:
            assert lines == 20 and leads >= 3, size
        if rest == others:
            assert block == packet["agenda"] and "agenda" not in _omitted(reply), size
            continue
        # Some of the other rows are gone, and nothing that is said of the agenda still counts them as shown.
        lost = (7 if day else 10) - sum(name.startswith(("waiting", "next")) for name in rest)
        assert "agenda" in _omitted(reply) and block.get("cut") == ({"rows": lost} if lost else None), size
        assert plans not in reply["limits"], size
        follow_ups = block.get(agenda.AGREED_UNDATED)
        assert bool(follow_ups) == (agenda.AGREED_UNDATED in block["counts"]) == ("follow-up" in reply["user_summary"]), size
        if follow_ups and "rows" not in follow_ups:
            assert follow_ups == {"more": 3, "move": agenda.MOVE_ALONE}, size
        elif follow_ups:
            assert len(follow_ups["rows"]) + follow_ups["more"] == block["counts"][agenda.AGREED_UNDATED] == 3, size
            assert follow_ups["read"] == {"plans": {"Garden plan": 1, "Kitchen plan": 1}} and "move" in follow_ups, size
        if day:
            short, counted = _dates_of(reply) == "short", ", and counts for the rest" * bool(follow_ups)
            said = "some items of Kitchen plan" if rest else f"item{' titles' if short else 's'} of Kitchen plan for today or overdue"
            dates = " Items for today or overdue stand without dates and plan." * bool(short and rest)
            assert f"The agenda shows only {said}{counted}.{dates}" in reply["limits"], size
            assert block["plans"] == ["Kitchen plan"]
        seen.add((day, bool(lines)))
    assert {(True, True), (False, False)} <= seen, seen
    assert came == set(range(len(others) + 1)), came


def _dates_of(reply: dict[str, Any]) -> str:
    """The form of the rows for the day: `whole`, `short` with only title, state and id, or `gone`."""
    rows = [row for part in DAY for row in reply["agenda"].get(part, ())]
    short = [row.keys() == {"title", "state", "id"} for row in rows]
    assert all(short) or not any(short), "the rows have two forms"
    return "gone" if not rows else "short" if short[0] else "whole"


def _with_dates(reply: dict[str, Any], packet: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """The reply with the rows for the day whole."""
    return {**reply, "agenda": {**reply["agenda"], **{part: packet["agenda"][part] for part in DAY}}, **changes}


def _without_dates(block: dict[str, Any]) -> dict[str, Any]:
    return {**block, **{part: [{name: row[name] for name in ("title", "state", "id")} for row in block[part]] for part in DAY}}


def _busy_day(**blocks: Any) -> dict[str, Any]:
    packet = _packet(agenda=_agenda(today=3, waiting=2, overdue=3, next_days=4), **blocks)
    packet["limits"] = [recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", "Kitchen plan")]
    return packet


def test_the_rows_for_the_day_give_up_their_dates_before_an_owed_line_goes() -> None:
    """The dates of six items took the room of the person's wishes."""
    packet, seen = _busy_day(stance=_stance(*WISHES)), set()
    for size, reply in _cuts(packet):
        dates, lines, leads = _dates_of(reply), len(_stance_of(reply)), _leads_of(reply)
        seen.add((dates, lines))
        if dates == "gone" or leads < 2:
            continue
        assert [row["id"] for part in DAY for row in reply["agenda"][part]] == [
            row["id"] for part in DAY for row in packet["agenda"][part]], size
        assert reply["agenda"]["counts"]["today"] == reply["agenda"]["counts"]["overdue"] == 3, size
        if dates == "whole" and lines < 3:
            # What went was longer than the dates. So the reply with all wishes and without the dates is too long.
            instead = {**reply, "stance": recall_fit._worded(packet)["stance"], "agenda": _without_dates(reply["agenda"])}
            assert recall_fit.text_chars(instead) > size, size
        if dates == "short":
            assert leads <= 3 or lines == 3, size
            assert "agenda" in _omitted(reply), size
            said = next(limit for limit in _limits(reply) if limit.startswith("The agenda shows"))
            assert ("item titles of Kitchen plan for today or overdue" in said) != ("without dates and plan" in said), size
            assert ("without dates and plan" in said) == bool(_later_rows(reply["agenda"])), size
    assert {("whole", 3), ("short", 3)} <= seen, seen


def test_the_dates_of_the_day_come_back_before_anything_else() -> None:
    """A long profile that did not fit leaves room: for the dates, and only then for the third lead and the rest."""
    # Brought by a working subject: a profile that the message selected would take the room of the day's rows instead.
    long = _entry("Cooking", COOKING, *(f"Dish {n} is served as the notes on it say. " * 4 for n in range(6)),
                  basis={"route": "subject"})
    packet = _busy_day(stance=_stance(*(f"Wish number {n} for every single chat of this person." for n in range(8))),
                       domain_profiles=_profiles(long))
    half = 4 * (len(stance.item_line(packet["stance"]["items"][0])) + 1)
    seen = set()
    for size, reply in _cuts(packet, range(2000, 6000, 25), stance_half=half):
        dates, lines, leads = _dates_of(reply), len(_stance_of(reply)), _leads_of(reply)
        if "Cooking" in _entries_of(reply) or dates == "gone" or lines < 4 or leads < 2:
            continue
        if dates == "short":
            # Not even the reply that has only what outlives the profile holds them.
            two = {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:2]}
            four = {"items": [{"ref": HOUSE, "lines": _stance_of(reply)[:4]}]}
            assert recall_fit.text_chars(_with_dates(reply, packet, task_context=two, stance=four)) + 60 > size, size
        seen.add((dates, min(leads, 3), lines == 8))
    assert {("short", 2, False), ("whole", 2, False), ("whole", 3, True)} <= seen, seen


@pytest.mark.parametrize("blocks", ({}, {"stance": {"state": "unchanged", "generation": "stance-g"}},
                                    {"domain_profiles": _profiles(_held("Cooking"))}), ids=("none", "stance held", "profile held"))
def test_the_dates_of_the_day_give_way_to_owed_lines_alone(blocks: dict[str, Any]) -> None:
    """Who owes nothing and asks what is on today gets the hours, not a second or third lead."""
    packet = _busy_day(**blocks)
    assert {_dates_of(reply) for _, reply in _cuts(packet)} == {"whole", "gone"}


def _rank(reply: dict[str, Any], half: int) -> tuple[int, ...]:
    """How much a reply holds of each part that the order lets go after the day's dates, the last to go first. The key
    `durable` does not count: the dates do not go for it."""
    amounts = _amounts(reply, half)
    return tuple(int(amounts[name]) for name in reversed(ORDER[ORDER.index("the day's dates") + 1:]) if name != "durable")


@pytest.mark.parametrize("rules", (2, 0))
@pytest.mark.parametrize("route", ("subject", "words", None), ids=("with a profile", "with a selected profile", "stance alone"))
def test_the_dates_of_the_day_go_only_where_the_reply_then_holds_more_in_the_order(
    monkeypatch: pytest.MonkeyPatch, route: str | None, rules: int,
) -> None:
    """With the dates gone, the rows themselves came back in place of the counts and took the room of the second lead.

    A profile that the message selected stands before the rows of the day, so beside it the reply without the short rows
    gives up the rows themselves: the short rows are then what it holds more."""
    packet = _busy_day(
        stance=_stance(*(f"Wish number {n} for every single chat of this person." for n in range(8))),
        capture_policy=prominence.capture_policy("silent", "advisory"),
        **({"domain_profiles": _profiles(_entry("Cooking", COOKING, "Cooks for two.", "Eats fish twice a week.", basis={"route": route}))} if route else {}),
        **({"standing_rules": _whole_packet(rules=rules)["standing_rules"]} if rules else {}))

    def rank(reply: dict[str, Any]) -> tuple[int, ...]:
        before = (len(_entries_of(reply)), _day_rows_of(reply)) if route == "words" else ()
        return (*before, *_rank(reply, 4))

    half = 4 * (len(stance.item_line(packet["stance"]["items"][0])) + 1)
    sizes = range(1500, 7000, 25)
    found = dict(_cuts(packet, sizes, stance_half=half))
    with monkeypatch.context() as patched:
        patched.setattr(recall_fit, "_day_in_short", lambda block: block)
        whole = dict(_cuts(packet, sizes, stance_half=half))
    assert found.keys() == whole.keys()
    short = [size for size, reply in found.items() if _dates_of(reply) == "short"]
    for size, reply in found.items():
        if size in short:
            assert rank(reply) > rank(whole[size]), size
        else:
            assert reply == whole[size], size
    assert short


@pytest.mark.parametrize("rules", (2, 0))
def test_the_dates_of_the_day_go_for_no_reply_with_fewer_wishes(monkeypatch: pytest.MonkeyPatch, rules: int) -> None:
    """Without the dates the second lead fitted, and it took the room of the wishes: both were gone, dates and wishes."""
    packet = _busy_day(
        stance=_stance(*WISHES), capture_policy=prominence.capture_policy("silent", "advisory"),
        **({"standing_rules": _whole_packet(rules=rules)["standing_rules"]} if rules else {}))
    sizes = range(1500, 7000, 5)
    found = dict(_cuts(packet, sizes, stance_half=2000))
    with monkeypatch.context() as patched:
        patched.setattr(recall_fit, "_day_in_short", lambda block: block)
        whole = dict(_cuts(packet, sizes, stance_half=2000))
    fewer = {size: (_stance_of(whole[size]), _stance_of(reply)) for size, reply in found.items()
             if len(_stance_of(reply)) < len(_stance_of(whole[size]))}
    assert not fewer
    assert any(len(_stance_of(reply)) > len(_stance_of(whole[size])) for size, reply in found.items())


@pytest.mark.parametrize("words, kept", ((0, 4), (16, 3)), ids=("the third lead goes", "the last wish goes too"))
def test_a_whole_profile_outlives_the_third_lead_and_the_rest_of_the_stance_beside_the_day(words: int, kept: int) -> None:
    """The reply with the dates kept its third lead and its last wish, although the profile fitted without the dates."""
    packet = _busy_day(
        stance=_stance(*(f"Wish number {n} for every single chat" + " and every letter" * words + "." for n in range(4))),
        domain_profiles=_profiles(_entry("Cooking", COOKING, "Cooks for two.", "Eats fish twice a week.", "Has one small oven.")))
    half = 3 * (len(stance.item_line(packet["stance"]["items"][0])) + 1)
    profile, traded = recall_fit._worded(packet)["domain_profiles"], set()
    for size, reply in _cuts(packet, range(1500, 6000, 10), stance_half=half):
        lines, leads = len(_stance_of(reply)), _leads_of(reply)
        if _dates_of(reply) == "gone" or lines < 3 or leads < 2:
            continue
        if "Cooking" in _entries_of(reply):
            traded.add((_dates_of(reply), lines, leads))
            continue
        # The reply with what outlives the profile, the profile, and no date is too long.
        instead = {
            **reply, "agenda": _without_dates(reply["agenda"]), "domain_profiles": profile,
            "stance": {**reply["stance"], "items": [{"ref": HOUSE, "lines": _stance_of(reply)[:3]}]},
            "task_context": {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:2]}}
        # The sentences on what is missing may take a few characters more.
        assert recall_fit.text_chars(instead) + 60 > size, (size, lines, leads)
    assert ("short", kept, 2) in traded, traded


def _durable_of(reply: dict[str, Any]) -> bool:
    return prominence.CAPTURE_DURABLE_KEY in reply["capture_policy"]


def _with_durable(reply: dict[str, Any], packet: dict[str, Any]) -> dict[str, Any]:
    key = prominence.CAPTURE_DURABLE_KEY
    return {**reply, "capture_policy": {**reply["capture_policy"], key: packet["capture_policy"][key]}}


@pytest.mark.parametrize("wishes", (WISHES, ()), ids=("all wishes there", "nothing is owed"))
def test_the_dates_of_the_day_stay_and_the_key_durable_goes(wishes: tuple[str, ...]) -> None:
    """The key is a hint for the agent, and the hours of the day can be what the person asked for."""
    packet = _busy_day(capture_policy=prominence.capture_policy("silent", "advisory"), **({"stance": _stance(*wishes)} if wishes else {}))
    traded = set()
    for size, reply in _cuts(packet, range(1500, 6000, 10), stance_half=2000):
        dates, lines = _dates_of(reply), len(_stance_of(reply))
        if _durable_of(reply) or lines < len(wishes) or dates == "gone":
            continue
        if dates == "short":
            # They went for a wish: beside them this reply is too long, also without the key.
            assert recall_fit.text_chars(_with_dates(reply, packet)) > size, size
            continue
        # Without the dates the key would fit: they did not go for it.
        instead = {**_with_durable(reply, packet), "agenda": _without_dates(reply["agenda"])}
        traded.add(recall_fit.text_chars(instead) + 120 <= size)
    assert True in traded, traded


@pytest.mark.parametrize("key_in_the_way", (False, True), ids=("too long without the key", "the key took its room"))
def test_the_dates_of_the_day_go_for_an_owed_line_beside_the_key_durable(key_in_the_way: bool) -> None:
    """A line after the first half goes before the key does, and the dates go for the line in each case."""
    policy = prominence.capture_policy("silent", "advisory")
    bare = {name: text for name, text in policy.items() if name != prominence.CAPTURE_DURABLE_KEY}
    blocks = {"stance": _stance(*(f"Wish number {n} for every single chat" + " and every letter" * 16 + "." for n in range(4)))}
    half = 2 * (len(stance.item_line(blocks["stance"]["items"][0])) + 1)
    packet, plain, seen = _busy_day(capture_policy=policy, **blocks), _busy_day(capture_policy=bare, **blocks), 0
    without = dict(_cuts(plain, range(1500, 6000, 10), stance_half=half))
    for size, reply in _cuts(packet, range(1500, 6000, 10), stance_half=half):
        if _dates_of(reply) != "short" or not _durable_of(reply) or len(_stance_of(reply)) != 4:
            continue
        if (_dates_of(without[size]) == "whole" and len(_stance_of(without[size])) == 4) is not key_in_the_way:
            continue
        # The same reply with the dates and the key has no room for the line that the dates went for.
        assert recall_fit.text_chars(_with_dates(reply, packet)) > size, size
        seen += 1
    assert seen


def test_a_missing_key_durable_is_no_missing_line() -> None:
    """`limits` counts the lines of the person. The key is none, and `omitted` names the policy whenever the key is gone."""
    packet = _busy_day(stance=_stance(*WISHES), capture_policy=prominence.capture_policy("silent", "advisory"))
    seen = set()
    for size, reply in _cuts(packet, range(1500, 6000, 10), stance_half=2000):
        all_there = len(_stance_of(reply)) == len(WISHES)
        said = [limit for limit in _limits(reply) if recall_fit._EVERY_CHAT in limit]
        assert not (all_there and said) and not any("durable" in limit for limit in _limits(reply)), size
        if not _durable_of(reply):
            assert "capture_policy" in _omitted(reply), size
            seen.add(all_there)
    assert True in seen, seen


@pytest.mark.parametrize("found", ("records", "positions"))
def test_the_key_durable_gives_its_room_to_the_only_find(found: str) -> None:
    """In the shortest status all that the turn reached comes back before the key, also where no step has taken the key."""
    blocks = {
        "records": {"state": "ready", "omitted": 0, "entries": [
            {"state": "ready", "summary": "Bills: 7 rows match. " + "Row: paid at the counter, 24 crowns. " * 20}]},
        "positions": {"state": "ready", "items": [
            {"title": "The kiln", "text": "Fire the glaze below 1200 degrees. " * 12, "ref": "evermatter://memory/kiln#u1"}]}}
    policy = prominence.capture_policy("silent", "advisory")
    bare = {name: text for name, text in policy.items() if name != prominence.CAPTURE_DURABLE_KEY}
    with_key, without = (_packet(task_context=None, capture_policy=block, **{found: blocks[found]}) for block in (policy, bare))
    seen = set()
    for size in range(500, _size(without), 5):
        plain, fitted = _fit(without, size), _fit(with_key, size)
        assert (plain is None) == (fitted is None), size
        if fitted is not None:
            assert (found in fitted.reply) == (found in plain.reply), size
            seen.add(_durable_of(fitted.reply))
    assert seen == {True, False}


def test_a_day_without_dates_has_no_short_form() -> None:
    packet = _busy_day(stance=_stance(*WISHES))
    packet["agenda"] = _without_dates(packet["agenda"])
    said = {limit for _, reply in _cuts(packet) for limit in _limits(reply) if limit.startswith("The agenda shows")}
    assert said and not any("item titles" in limit or "without dates" in limit for limit in said)


@pytest.mark.parametrize("wishes", (WISHES, ()), ids=("a line is owed", "nothing is owed"))
@pytest.mark.parametrize("words", (1, 40), ids=("ordinary rows", "long rows"))
def test_no_later_lead_takes_the_room_of_the_next_row(words: int, wishes: tuple[str, ...]) -> None:
    """The rows left as one group, so a long group stayed away whole while leads after the third came back in its place."""
    block = _agenda(today=3, waiting=3, overdue=3, next_days=4)
    for part in agenda.PARTS:
        for row in block[part]:
            row["title"] += " and say the size" * words
    packet = _packet(agenda=block, stance=_stance(*wishes) if wishes else None)
    others, places, seen = _later_rows(block), recall_fit._later_rows(block), 0
    for size, reply in _cuts(packet):
        there = _later_rows(reply["agenda"])
        assert there == others[:len(there)], size
        if there == others or _leads_of(reply) <= 3:
            continue
        # The same reply with three leads and one row more is too long.
        one_more = recall_fit._agenda_less(block, recall_fit._AGENDA_DAY, places[:len(there) + 1])
        assert len(_later_rows(one_more)) == len(there) + 1
        three = {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:3]}
        assert recall_fit.text_chars({**reply, "agenda": one_more, "task_context": three}) > size, size
        seen += 1
    assert seen or words == 1


def test_a_long_row_holds_back_the_shorter_rows_behind_it() -> None:
    """A block stops at its first item that does not fit. So the rows behind it are counts, and later leads take the room."""
    block = _agenda(today=1, waiting=3, overdue=1, next_days=4)
    block["waiting"][1]["title"] += " and say the size" * 200
    packet, others, seen = _packet(agenda=block), _later_rows(block), 0
    for size, reply in _cuts(packet):
        there = _later_rows(reply["agenda"])
        assert there == others[:len(there)], size
        if len(there) != 1 or _leads_of(reply) <= 3:
            continue
        # The row behind the long one would fit beside three leads.
        behind = {**reply["agenda"], "waiting": [block["waiting"][0], block["waiting"][2]]}
        three = {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:3]}
        assert recall_fit.text_chars({**reply, "agenda": behind, "task_context": three}) <= size, size
        assert reply["agenda"]["cut"] == {"rows": 6} and reply["agenda"]["counts"]["waiting"] == 3, size
        seen += 1
    assert seen


@pytest.mark.parametrize("names", ("Kitchen plan", "Kitchen plan and Garden plan", "Kitchen plan, Garden plan and Lamp plan"))
def test_the_sentence_on_the_rows_for_the_day_reads_right_with_one_plan_and_with_several(names: str) -> None:
    packet = _packet(agenda=_agenda(today=2, overdue=1, next_days=5), limits=None)
    packet["limits"] = [recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", names)]
    said = {limit for _, reply in _cuts(packet) if "today" in reply["agenda"] and "next_days" not in reply["agenda"]
            for limit in reply["limits"] if "agenda" in limit}
    assert said == {f"The agenda shows only items of {names} for today or overdue."}


def _said_of_the_agenda(block: dict[str, Any]) -> dict[tuple[str, bool], set[int]]:
    """Each sentence on a part of the agenda's rows, whether the reply counts the agreed follow-ups, and how many it shows."""
    packet = _packet(agenda=block, limits=None)
    packet["limits"] = [recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", "Kitchen plan")]
    said: dict[tuple[str, bool], set[int]] = {}
    for _, reply in _cuts(packet):
        if "today" in reply["agenda"] and "agenda" in _omitted(reply):
            sentence, = (limit for limit in reply["limits"] if "agenda" in limit)
            follow_ups = reply["agenda"].get(agenda.AGREED_UNDATED, {}).get("rows", ())
            said.setdefault((sentence, agenda.AGREED_UNDATED in reply["agenda"]["counts"]), set()).add(len(follow_ups))
    return said


def test_the_agendas_sentence_claims_no_count_of_follow_ups_where_all_of_them_left() -> None:
    """Where not even their count has room, "counts for the rest" was not true. A sentence that names them without their
    rule could read as leave to raise them, so the reply only stops claiming the count."""
    block = _agenda(today=2, waiting=2, overdue=1, next_days=3)
    assert _said_of_the_agenda(block) == {
        ("The agenda shows only items of Kitchen plan for today or overdue.", False): {0},
        ("The agenda shows only some items of Kitchen plan.", False): {0},
        ("The agenda shows only some items of Kitchen plan, and counts for the rest.", True): {0, 1}}
    # Their count is longer than an ordinary row, and shorter than a long one.
    block["waiting"][0]["title"] += " and say the size" * 40
    day = "The agenda shows only items of Kitchen plan for today or overdue, and counts for the rest."
    assert _said_of_the_agenda(block)[day, True] == {0}


def _long_rule(block: dict[str, Any]) -> dict[str, Any]:
    """The agenda with the engine's own rule on the follow-ups, which is longer than a row."""
    return {**block, agenda.AGREED_UNDATED: {**block[agenda.AGREED_UNDATED], "move": agenda.MOVE}}


def test_the_count_of_the_follow_ups_stays_with_the_short_rule_where_their_rows_left() -> None:
    """No other surface brings an agreed follow-up up unasked, so a reply without a word of them reads as nothing to do."""
    block = _long_rule(_agenda(today=2, waiting=2, overdue=1, next_days=3))
    block[agenda.AGREED_UNDATED]["put_off"] = 2
    counted, seen = {"more": 3, "put_off": 2, "move": agenda.MOVE_ALONE}, set()
    for size, reply in _cuts(_packet(agenda=block, stance=_stance(*WISHES))):
        part = reply["agenda"].get(agenda.AGREED_UNDATED)
        if part is None:
            assert agenda.AGREED_UNDATED not in reply["agenda"]["counts"] and "follow-up" not in reply["user_summary"], size
        else:
            assert reply["agenda"]["counts"][agenda.AGREED_UNDATED] == 3 and "3 agreed follow-ups" in reply["user_summary"], size
            assert part == counted if "rows" not in part else part["move"] == agenda.MOVE, size
        # Without the count, the same reply with at most three leads and the count is too long.
        if part is None and _leads_of(reply) > 3:
            three = {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:3]}
            more = {**reply["agenda"], "counts": block["counts"], agenda.AGREED_UNDATED: counted}
            summary = reply["user_summary"] + " and 3 agreed follow-ups"
            assert recall_fit.text_chars({**reply, "agenda": more, "task_context": three, "user_summary": summary}) > size, size
        seen.add("gone" if part is None else "rows" if "rows" in part else "count")
    assert seen == {"gone", "count", "rows"}


@pytest.mark.parametrize("words", (1, 12), ids=("ordinary rows", "long rows"))
def test_the_count_of_the_follow_ups_costs_no_row_no_owed_line_and_no_lead_before_the_fourth(
    words: int, monkeypatch: pytest.MonkeyPatch,
) -> None:
    block = _long_rule(_agenda(today=2, waiting=2, overdue=1, next_days=3))
    for part in agenda.PARTS:
        for row in block[part]:
            row["title"] += " and say the size" * words
    packet = _packet(agenda=block, stance=_stance(*WISHES), domain_profiles=_profiles(_entry("Cooking", COOKING, "Cooks for two.")))

    def held(reply: dict[str, Any]) -> tuple[Any, ...]:
        day = [row["id"] for part in ("today", "overdue") for row in reply["agenda"].get(part, ())]
        return (day, _later_rows(reply["agenda"]), _stance_of(reply), _entries_of(reply), min(_leads_of(reply), 3),
                "standing_rules" in reply)

    with_count = dict(_cuts(packet))
    monkeypatch.setattr(recall_fit, "_follow_ups_counted", lambda block: None)
    without = dict(_cuts(packet))
    assert {size: held(reply) for size, reply in with_count.items()} == {size: held(reply) for size, reply in without.items()}
    assert any(_leads_of(with_count[size]) < _leads_of(without[size]) for size in without), "the count takes a later lead's room"


def test_the_count_of_the_follow_ups_frees_room_only_where_no_row_of_them_stands() -> None:
    """Its step is a fallback for the rows, no saving of its own: beside a row, the count and the full rule stay."""
    packet = _packet(agenda=_agenda(today=1, waiting=1))
    work = recall_fit._Cutting(
        packet, recall_summary.project(packet), {}, 0, turn=TURN, own_chars=500, stance_half=0, opens=_refs_open(packet)(),
        grows=True, policy_in_full=True)

    def chars(rows: int, count: int) -> int:
        levels = {**work.full, recall_fit._LATER: rows, recall_fit._AGREED: count}
        return recall_fit.text_chars(work._compose(levels, recall_fit._WHOLE).reply)

    rows = work.full[recall_fit._LATER]
    assert rows == 4 and all(chars(held, 1) == chars(held, 0) for held in (3, 4)), "a follow-up stands"
    assert all(chars(held, 1) > chars(held, 0) for held in (0, 1, 2)), "none does"


def test_follow_ups_that_the_engine_only_counted_are_no_row_that_left() -> None:
    block = _agenda(today=2, waiting=2, overdue=1, next_days=3)
    block[agenda.AGREED_UNDATED] = {"more": 3, "move": agenda.MOVE_ALONE}
    whole = 0
    for size, reply in _cuts(_packet(agenda=block)):
        if len(_later_rows(reply["agenda"])) == len(_later_rows(block)) and agenda.AGREED_UNDATED in reply["agenda"]:
            assert reply["agenda"] == block and "agenda" not in _omitted(reply), size
            whole += 1
    assert whole


def test_the_agendas_sentence_still_names_the_counts_where_no_follow_up_left() -> None:
    block = _agenda(today=2, waiting=2, overdue=1, next_days=3)
    del block[agenda.AGREED_UNDATED], block["counts"][agenda.AGREED_UNDATED]
    assert {sentence for sentence, _ in _said_of_the_agenda(block)} == {
        "The agenda shows only items of Kitchen plan for today or overdue, and counts for the rest.",
        "The agenda shows only some items of Kitchen plan, and counts for the rest."}


def test_a_skill_of_the_turn_costs_the_agenda_no_row() -> None:
    skill = {"kind": "skill", "name": "Guest menu", "summary": "Plans what to cook for guests. " * 6, "ref": "evermatter://memory/menu"}
    skills = {"state": "ready", "advice": "Open one that covers the turn.", "turn_items": [skill], "items": []}
    blocks = {"agenda": _agenda(today=3, overdue=1), "task_context": _leads(2)}
    for size, reply in _cuts(_packet(skills=skills, **blocks), own_chars=2000):
        plain = _fit(_packet(**blocks), size)
        assert plain is not None and ("today" in reply["agenda"]) == ("today" in plain.reply["agenda"]), size


# --------------------------------------------------------------------------- #
# 2.6 The definitions
# --------------------------------------------------------------------------- #


def test_the_meanings_of_the_categories_go_before_a_line_and_no_line_is_said_to_be_missing() -> None:
    entries = (_entry("Cooking", COOKING, "Cooks for two."),
               _entry("Garden", GARDEN, {"categories": ["watering"], "text": "Waters in the evening. " * 8}))
    meanings = [{"category": "preference", "definition": "What the person likes better. " * 4},
                {"category": "watering", "definition": "How a bed gets its water. " * 4, "refs": [f"{GARDEN}#unit-0"]}]
    packet = _packet(stance=_stance(*WISHES), agenda=_agenda(today=1, next_days=3), domain_profiles=_profiles(
        *entries, category_definitions=meanings, definitions_omitted=1))
    seen = set()
    for size, reply in _cuts(packet):
        block, lines = reply.get("domain_profiles"), len(_stance_of(reply))
        if block is None:
            continue
        shown = [item["category"] for item in block.get("category_definitions", ())]
        entries_held = _entries_of(reply)
        assert block["definitions_omitted"] == 1 + 2 - len(shown), size
        assert all(text.startswith("[") for texts in entries_held.values() for text in texts), size
        if len(shown) < 2 and (_leads_of(reply) > 3 or _later_rows(reply["agenda"])):
            # They come back before a row and a later lead, so there they are too long for the room.
            before = {**reply, "domain_profiles": {**block, "category_definitions": meanings},
                      "agenda": recall_fit._agenda_less(reply["agenda"], recall_fit._AGENDA_DAY),
                      "task_context": {**reply["task_context"], "candidates": reply["task_context"]["candidates"][:3]}}
            assert recall_fit.text_chars(before) > size, size
        if shown:
            # A part comes back alone where the owed one before it was too long for the room.
            assert (lines == 3 and len(entries_held) == 2) or "Garden" not in entries_held, size
        if "Garden" not in entries_held:
            assert "watering" not in shown, size
        if lines == 3 and len(entries_held) == 2:
            assert "domain_profiles" not in _omitted(reply) and not _said(reply), size
            assert "profile_generations" in _names_in_token(reply), size
            seen.add(len(shown))
    assert {0, 2} <= seen, seen


# --------------------------------------------------------------------------- #
# 3.2 to 3.5 The sizes, the first half, the search and the count
# --------------------------------------------------------------------------- #


def _texted(text: str) -> dict[str, Any]:
    """A packet whose every text needs escapes or takes more bytes than characters."""
    packet = _packet(
        stance=_stance(*(f"{text} {n}" for n in range(6)), omitted=3),
        domain_profiles=_profiles(_entry("Cooking", COOKING, text, text), _entry("Garden", GARDEN, text * 3)),
        agenda=_agenda(today=2, waiting=2, overdue=1, next_days=2), task_context=_leads(8, said=text * 4))
    return packet


@pytest.mark.parametrize("grows", (True, False))
@pytest.mark.parametrize("text", ("Cooks for two and sets the table early.", 'Kala "kaks korda"\t\\ nädalas öö. 料理は二人分です。 🐟'))
def test_every_size_counts_exactly_what_its_reply_lacks(text: str, grows: bool) -> None:
    packet = _texted(text)
    lines = {entry["label"]: len(entry["lines"]) for entry in packet["domain_profiles"]["profiles"]}
    forms = set()
    for size, reply in _cuts(packet, stance_half=300, grows=grows):
        lost = 6 - len(_stance_of(reply))
        gone = [label for label in lines if label not in _entries_of(reply)]
        cut, said = lost + sum(lines[label] for label in gone), _said(reply)
        if "stance" in reply:
            assert reply["stance"]["omitted"] == 3 + lost, size
        else:
            assert "stance" in _omitted(reply), size
        assert ("stance" in _omitted(reply)) == bool(lost), size
        assert ("domain_profiles" in _omitted(reply)) == bool(gone), size
        if not said:
            # The sentence also goes where its room would take the agenda's rows for the day.
            assert (not _leads_of(reply) or _limits(reply)[0] == recall_fit._SHORT_LIMIT or not _omitted(reply)
                    or "today" in reply["agenda"]), size
            continue
        numbers = [int(word) for word in said.replace(";", " ").replace(".", " ").split() if word.isdigit()]
        assert numbers[0] == cut + 3 and "the list for every chat is full." in said, size
        assert not (cut and grows) or cut in numbers, size
        assert ("max_chars 20000" in said) == (grows and cut > 0), size
        assert (f"{HOUSE}" in said or COOKING in said or GARDEN in said) == (not grows and cut > 0), size
        if _is_whole(said) and cut:
            assert all(label in said for label in gone) and ("every chat" in said.partition(")")[0]) == bool(lost), size
        # The long form never costs the second lead, nor a day whose rows had to go.
        assert not _is_whole(said) or (_leads_of(reply) >= 2 and "today" in reply["agenda"]), size
        forms.add(_is_whole(said))
    assert forms == {True, False}


RECALL, READ = "activate_context", "read_memory"


@pytest.mark.parametrize("cut, bound, whole, short", (
    (4, 3, "7 of the person's standing lines are not in this reply. Before you write or decide for them, call {recall} again "
     "with max_chars 20000 for 4 of them (Cooking, every chat). The other 3 have no room: the list for every chat is full.",
     "7 standing lines missing: recall 4 with max_chars 20000; for 3 the list for every chat is full."),
    (4, 0, "4 of the person's standing lines are not in this reply. Before you write or decide for them, call {recall} again "
     "with max_chars 20000 (Cooking, every chat).",
     "4 standing lines missing: recall again with max_chars 20000."),
    (0, 3, "3 of the person's standing lines are not in this reply. They have no room: the list for every chat is full.",
     "3 standing lines missing: the list for every chat is full."),
    (1, 0, "1 of the person's standing lines is not in this reply. Before you write or decide for it, call {recall} again "
     "with max_chars 20000 (Cooking, every chat).",
     "1 standing line missing: recall again with max_chars 20000."),
    (0, 1, "1 of the person's standing lines is not in this reply. It has no room: the list for every chat is full.",
     "1 standing line missing: the list for every chat is full."),
    (1, 1, "2 of the person's standing lines are not in this reply. Before you write or decide for them, call {recall} again "
     "with max_chars 20000 for 1 of them (Cooking, every chat). The other has no room: the list for every chat is full.",
     "2 standing lines missing: recall 1 with max_chars 20000; for 1 the list for every chat is full."),
))
def test_the_sentence_names_only_the_causes_that_apply(cut: int, bound: int, whole: str, short: str) -> None:
    recall = capabilities.active_spell_call(RECALL, {})[0]

    said = [recall_fit._lines_missing(cut, bound, "Cooking, every chat", [], short=form) for form in (False, True)]

    assert said == [whole.format(recall=recall), short]


@pytest.mark.parametrize("cut, bound, pages, whole, short", (
    (4, 0, 1, "4 of the person's standing lines are not in this reply. Before you write or decide for them, open {page} with {read} "
     "(every chat).", "4 standing lines missing: open {page} with {read}."),
    (4, 2, 1, "6 of the person's standing lines are not in this reply. Before you write or decide for them, open {page} with {read} "
     "for 4 of them (every chat). The other 2 have no room: the list for every chat is full.",
     "6 standing lines missing: open {page} with {read}; for 2 the list for every chat is full."),
    (4, 0, 2, "4 of the person's standing lines are not in this reply. Before you write or decide for them, open {page} with {read} "
     "for the first of 4 (every chat).", "4 standing lines missing: open {page} with {read} for the first."),
    (3, 2, 2, "5 of the person's standing lines are not in this reply. Before you write or decide for them, open {page} with {read} "
     "for the first of 3 (every chat). The other 2 have no room: the list for every chat is full.",
     "5 standing lines missing: open {page} with {read} for the first; for 2 the list for every chat is full."),
    (1, 2, 1, "3 of the person's standing lines are not in this reply. Before you write or decide for them, open {page} with {read} "
     "for 1 of them (every chat). The other 2 have no room: the list for every chat is full.",
     "3 standing lines missing: open {page} with {read}; for 2 the list for every chat is full."),
))
def test_at_the_largest_size_the_sentence_names_the_page_to_read(cut: int, bound: int, pages: int, whole: str, short: str) -> None:
    """Both forms say that the page is for the first of the lines exactly when the others stand on other pages."""
    named = {"page": HOUSE, "read": capabilities.active_spell_call(READ, {})[0]}

    said = [recall_fit._lines_missing(cut, bound, "every chat", [HOUSE, COOKING][:pages], short=form) for form in (False, True)]

    assert said == [whole.format(**named), short.format(**named)]


def test_the_count_of_the_stances_own_bound_is_told_in_a_reply_that_fits() -> None:
    packet = _packet(stance=_stance(*WISHES, omitted=3))
    fitted = _fit(packet, _size(packet))

    assert fitted is not None and fitted.reply["stance"]["omitted"] == 3
    assert not _said(fitted.reply), "the number stands on the block, and nothing was cut"
    plain = _fit(_packet(stance=_stance(*WISHES)), 8000)
    assert plain is not None and set(plain.reply["stance"]) == {"items"}


@pytest.mark.parametrize("texts, bound, half", (
    (("Ten words that say what holds in every single chat.",) * 6, 6, 3),
    (("A very long wish. " * 30, "Be brief.", "Be kind."), 3, 1),
    (("Be brief.", "A very long wish. " * 30, "Be kind."), 3, 1),
))
def test_the_first_half_is_measured_as_the_stances_own_bound_measures(texts: tuple[str, ...], bound: int, half: int) -> None:
    items = _lines(HOUSE, texts)
    assert len(items) == bound
    room = stance.chars({"items": items}) // 2

    assert recall_fit._first_half(items, room) == half
    assert recall_fit._first_half(items, 0) == 1


def test_one_short_line_is_held_whenever_the_reply_with_it_fits() -> None:
    """The sentence that counts a missing line is longer than the line, so a reply can grow by one step."""
    packet = _packet(stance=_stance("Be brief."), task_context=_leads(3))
    with_line = _fit(packet, _size(packet) - 60)
    assert with_line is not None and _stance_of(with_line.reply) == ["Be brief."]
    least = min(size for size in range(1000, _size(packet)) if (fitted := _fit(packet, size)) and _stance_of(fitted.reply))
    for size in range(least - 200, least + 200):
        fitted = _fit(packet, size)
        assert fitted is not None
        held = _stance_of(fitted.reply) == ["Be brief."]
        assert held or not _line_fits_too(packet, fitted, size), size


def _line_fits_too(packet: dict[str, Any], fitted: recall_fit.Fitted, size: int) -> bool:
    """Whether the reply with the line in it, and without the words that say it is missing, fits."""
    reply = copy.deepcopy(fitted.reply)
    reply["limits"] = [limit for limit in reply["limits"] if MISSING not in limit]
    reply["omitted"] = [name for name in reply["omitted"] if name != "stance"]
    reply["stance"] = {"items": [{"ref": HOUSE, "lines": ["Be brief."]}]}
    reply["continuity"] = packet["continuity"]
    return recall_fit.text_chars(reply) <= size


def test_the_sentence_costs_no_second_lead_no_rule_and_no_word_of_the_shortest_status() -> None:
    long = _stance(*(f"{wish} " * 6 for wish in WISHES))
    leads = _packet(stance=long, task_context=_leads(2))
    kept = [reply for _, reply in _cuts(leads, range(900, _size(leads), 5)) if _leads_of(reply) == 2 and _said(reply)]
    assert any(not _is_whole(_said(reply)) for reply in kept), "the second lead stays beside the short form"

    ruled = _whole_packet(rules=2)["standing_rules"]
    rules = _packet(stance=long, task_context=None, standing_rules=ruled)
    bare = _packet(task_context=None, standing_rules=ruled)
    without = 0
    for size, reply in _cuts(rules, range(500, _size(rules), 10)):
        plain = _fit(bare, size)
        held = len((reply.get("standing_rules") or {}).get("items", ()))
        assert plain is None or held >= len(plain.reply["standing_rules"]["items"]), size
        if held == 2 and not _stance_of(reply) and _limits(reply)[0] != recall_fit._SHORT_LIMIT:
            without += not _said(reply)
            assert "stance" in _omitted(reply), size
    assert without, "both rules stay where only the sentence leaves"

    small = _packet(stance=_stance(*WISHES), task_context=_leads(1), standing_rules=None)
    shortest = [reply for _, reply in _cuts(small, range(500, _size(small), 5))
                if _limits(reply)[0] == recall_fit._SHORT_LIMIT and len(_stance_of(reply)) == 1]
    assert shortest and all(not _said(reply) and "stance" in _omitted(reply) and reply["stance"]["omitted"] == 2
                            and _leads_of(reply) == 1 for reply in shortest)


def test_every_form_of_a_stance_line_shows_when_it_is_due_for_review() -> None:
    """The move says that the check date of a line has passed, and the long form of the line did not say of which."""
    packet = _packet(stance=_stance({"text": WISHES[0], "review_due": "2026-04-01"}, *WISHES[1:]))

    whole, cut = recall_summary.project(packet), _fit(packet, _size(packet) - 1)

    assert whole["stance"]["items"][0] == {"ref": f"{HOUSE}#unit-0", "text": WISHES[0], "review_due": "2026-04-01"}
    assert cut is not None and cut.reply["stance"]["items"][0]["lines"][0] == f"{WISHES[0]} (review due 2026-04-01)"


def test_the_moves_words_for_a_reference_stand_in_its_text() -> None:
    """The fit replaces them in a move that is worded elsewhere."""
    from evermatter import read_next_action

    text = read_next_action.templates("recall", "read_page", "search")["task_read"]

    assert read_next_action.TASK_REF in text
    longest = json.dumps(text.replace(read_next_action.TASK_REF, read_next_action.TASK_REF_MIXED))
    assert len(longest) - 2 <= read_next_action.MAX_CHARS


def test_a_standing_line_never_costs_a_row_to_raise() -> None:
    """The sentence that counts the missing wishes took the room of a lead or a rule, so the reply fell back to the
    agenda's counts and dropped every row to raise."""
    def row(title: str, name: str, **more: Any) -> dict[str, Any]:
        return {"title": title, "in": "Kitchen plan", "state": "open", "starts": "2026-03-02", "id": name, **more}

    block = {"available": True, "day": "Monday 2 March", "counts": {"today": 2, "next_days": 2},
             "plans": ["Kitchen plan"], "raise_rule": agenda.RAISE_RULE,
             "today": [row(f"Check the tide table {n}", f"today-{n}") for n in range(2)],
             "next_days": [row("Paddle hire voucher from the rowing club, ends 4 March", "next-0", **{"raise": True}),
                           row("Check the tide table later", "next-1")]}
    rules = {"state": "ready", "supersession": "checked", "overflow_refs": [], "omitted": 0, "about": "Rules in force. " * 20,
             "items": [{"title": "Rule", "text": "Sand before the second coat.", "ref": f"{HOUSE}#sanding"}]}
    given = {"agenda": block, "standing_rules": rules,
             "task_context": _leads(4, said="Two coats of tung oil on the hull, sanded between. " * 6),
             "capture_policy": prominence.capture_policy("silent", "advisory")}
    wishes = _stance("Gives lengths in feet.", "Names the source of each price.", "Keeps a packing list short.")
    without = _packet(**given)

    def warns(fitted: recall_fit.Fitted | None) -> bool:
        return fitted is not None and any(
            row.get("raise") for part in agenda.PARTS for row in fitted.reply["agenda"].get(part, ()))

    warned = [size for size in range(1200, 5000, 10) if warns(_fit(without, size))]
    assert warned
    with_wishes = _packet(**given, stance=wishes)
    # The reply names the block that it dropped: that takes less than these characters.
    assert not [size for size in warned if not warns(_fit(with_wishes, size + 10))]


def test_the_durable_sentence_never_costs_a_row_to_raise_beside_a_find() -> None:
    """The sentence took the room of a block of rows, so the shortest status won for that block and dropped every row to
    raise."""
    def row(n: int, **more: Any) -> dict[str, Any]:
        return {"title": f"Return the borrowed paddles to the rowing club, lot {n}", "in": "Boat plan", "state": "open",
                "starts": "2026-03-02", "ends": "2026-03-05", "id": f"overdue-{n}",
                "detail": "Ring the harbour office first, they keep the gate key.", **more}

    block = {"raise_rule": agenda.RAISE_RULE, "overdue": [row(1, **{"raise": True}), row(2)]}
    found = {"about": "Rows.", "omitted": 0, "entries": [
        {"state": "ready", "collection": {"title": "Pantry", "ref": "evermatter://memory/pantry"}, "reached_by": "exact_alias",
         "rows": [{"item": "tung oil", "note": "Two tins on the top shelf, one open."}]}]}
    policy = prominence.capture_policy("silent", "advisory")
    plain = {key: value for key, value in policy.items() if key != prominence.CAPTURE_DURABLE_KEY}
    without, with_it = (_packet(agenda=block, records=found, capture_policy=of, task_context=None)
                        for of in (plain, policy))

    def warns(fitted: recall_fit.Fitted | None) -> bool:
        return fitted is not None and any(
            item.get("raise") for part in agenda.PARTS for item in fitted.reply["agenda"].get(part, ()))

    warned = [size for size in range(1000, 4000, 10) if warns(_fit(without, size))]
    assert warned
    assert not [size for size in warned if not warns(_fit(with_it, size + 10))]


@pytest.mark.parametrize(("change", "said", "unsaid"), [
    # Some dated rows left, and the others for the day stand without their dates.
    ({"today": [{"title": "Order", "state": "open", "id": "today-0"}], "next_days": [{"raise": True}]},
     ("most urgent items of Work", "without dates and plan"), ()),
    # The count of the follow-ups left too.
    ({"counts": {}, "next_days": [{"raise": True}], agenda.AGREED_UNDATED: None},
     ("most urgent items of Work",), ("counts", "agreed follow-ups")),
    # Every dated row is there, and the follow-ups are not.
    ({agenda.AGREED_UNDATED: None}, ("most urgent items of Work",), ("agreed follow-ups",)),
], ids=["dates gone", "count gone", "follow-ups gone"])
def test_a_cut_agenda_with_a_row_to_raise_says_what_it_lost(
    change: dict[str, Any], said: tuple[str, ...], unsaid: tuple[str, ...],
) -> None:
    was = {"raise_rule": agenda.RAISE_RULE, "counts": {agenda.AGREED_UNDATED: 2},
           "today": [{"title": "Order", "state": "open", "id": "today-0", "starts": "2026-03-02"}],
           "next_days": [{"raise": True}, {"title": "Later"}], agenda.AGREED_UNDATED: {"rows": [{"title": "Oil"}]}}
    now = {name: value for name, value in (was | change).items() if value is not None}
    whole = recall_summary._LIMIT_PLANNING_AGENDA.replace("<names>", "Work")

    sentence = recall_fit._agenda_said(whole, recall_fit._agenda_shows(was, now, recall_fit._MARKED))

    assert all(part in sentence for part in said), sentence
    assert not any(part in sentence for part in unsaid), sentence


def _tastings(*sizes: int) -> dict[str, Any]:
    """A block of rows with so many collections, each with so many rows, reached by the words of the message."""
    entries = []
    for place, size in enumerate(sizes):
        rows = [{"id": f"cup-{place}-{n}", "values": {"roaster": "North Mill", "verdict": "Bright, a little sour. " * 6}}
                for n in range(size)]
        entries.append({"summary": f"Tastings {place}: {size} rows by date.", "reached_by": "words", "state": "ready",
                        "collection": {"title": f"Tastings {place}", "ref": f"evermatter://memory/{place}" + "a" * 30},
                        "order": "tasted_on", "total": size, "truncated": False, "rows": rows})
    return {"entries": entries}


def _row_ids(reply: dict[str, Any]) -> list[str]:
    return [row["id"] for entry in reply.get("records", {}).get("entries", ()) for row in entry.get("rows", ())]


def test_a_full_reply_keeps_the_first_rows_of_a_reached_collection() -> None:
    """The rows that the turn asked about outlast the agenda's unmarked rows and the later leads."""
    packet = _packet(records=_tastings(6), agenda=_agenda(today=5, overdue=4, waiting=6, next_days=8),
                     stance=_stance(*(f"Keeps answers short, rule {n}." for n in range(12))))

    for size, reply in _cuts(packet, range(3500, 8001, 250)):
        shown = _row_ids(reply)
        assert shown[:1] == ["cup-0-0"], size
        if len(shown) < 6:
            entry = reply["records"]["entries"][0]
            assert entry["state"] == "ready" and entry["summary"].startswith("Cut to fit: only the first"), size
            assert entry["left_out"]["rows"] == 6 - len(shown), size


def _ids_of(form: dict[str, Any]) -> set[str]:
    return {row["id"] for entry in form["entries"] for row in entry.get("rows", ())}


def _heading(name: str) -> dict[str, Any]:
    """A collection with no rows here: its sums stand elsewhere, or its store was busy."""
    return {"summary": f"{name}: its store was busy. Read it with the call that this line gives, page by page.",
            "reached_by": "words", "state": "header",
            "collection": {"title": name, "ref": "evermatter://memory/" + "b" * 32}}


#: Blocks of rows of the shapes in which a form can drop a row that a shorter form held.
_SHAPES = {
    "a heading before a list": {"entries": [_heading("Cellar"), *_tastings(6)["entries"]]},
    "one row, then six": _tastings(1, 6),
    "two lists of five": _tastings(5, 5),
    "three lists": _tastings(5, 4, 3),
    "one row": _tastings(1),
    "one row and a heading": {"entries": [*_tastings(1)["entries"], _heading("Cellar")]},
}


@pytest.mark.parametrize("shape", _SHAPES)
def test_each_form_of_rows_holds_every_row_of_the_form_before_it(shape: str) -> None:
    block = _SHAPES[shape]

    forms, few = recall_fit._row_forms(block)

    assert forms[-1] is block and 1 <= few <= len(forms)
    for less, more in pairwise(forms):
        assert _ids_of(less) <= _ids_of(more), shape
    assert len(_ids_of(forms[0])) == 1
    # The protected forms end with two rows of each of the first two lists that have so many.
    assert len(_ids_of(forms[few - 1])) == min(
        4, sum(min(2, len(entry.get("rows", ()))) for entry in block["entries"]))


def test_a_block_that_no_row_stands_in_has_no_short_form() -> None:
    assert recall_fit._row_forms({"entries": [_heading("Empty")]}) == ([], 0)


def test_a_cut_entry_says_that_rows_are_missing_and_keeps_its_own_words() -> None:
    forms, _few = recall_fit._row_forms(_tastings(6))

    entry = forms[0]["entries"][0]
    assert entry["summary"] == "Cut to fit: only the first 1 of these rows is here. Tastings 0: 6 rows by date."
    assert entry["left_out"]["rows"] == 5 and entry["truncated"] and entry["state"] == "ready"


@pytest.mark.parametrize("shape", _SHAPES)
def test_a_full_reply_keeps_the_first_rows_of_every_shape(shape: str) -> None:
    """A reached list keeps its first row beside a full agenda, also a list of one row and a list behind a heading."""
    packet = _packet(records=_SHAPES[shape], agenda=_agenda(today=5, overdue=4, waiting=6, next_days=8),
                     stance=_stance(*(f"Keeps answers short, rule {n}." for n in range(12))))

    for size, reply in _cuts(packet, range(3500, 8001, 250)):
        assert _row_ids(reply)[:1] == ["cup-0-0"], size
        if shape == "two lists of five" and size >= 6000:
            assert {"cup-0-1", "cup-1-0", "cup-1-1"} <= set(_row_ids(reply)), size


def test_an_unnamed_size_grows_for_the_rows_and_takes_nothing_else_along() -> None:
    """What answers the turn is not cut to fit the default size; the general lists are."""
    packet = _packet(records=_tastings(6), agenda=_agenda(today=5, overdue=4, waiting=6, next_days=8),
                     map={"description": "Where things are.", "items": [
                         {"title": f"Notebook {n}", "ref": f"map-{n}"} for n in range(60)]})
    named = _fit(packet, 2500)
    grown = recall_fit.fit(packet, {}, 2500, turn=TURN, opens=_refs_open(packet), carry=20_000)

    assert named is not None and grown is not None
    assert len(_row_ids(named.reply)) < 6
    assert len(_row_ids(grown.reply)) == 6
    assert "map" not in grown.reply and "map" in grown.reply["omitted"]
    assert recall_fit.text_chars(grown.reply) > 2500


def test_an_unnamed_size_still_stops_at_what_the_client_carries() -> None:
    """Past the client's own ceiling the needed parts are cut too, and the reply says what it left out."""
    packet = _packet(records=_tastings(6), task_context=_leads(3))
    grown = recall_fit.fit(packet, {}, 1500, turn=TURN, opens=_refs_open(packet), carry=2600)

    assert grown is not None
    assert len(json.dumps(grown.reply, ensure_ascii=False, separators=(",", ":")).encode()) <= 2600
    assert "records" in grown.reply["omitted"] or "task_context" in grown.reply["omitted"]


def _day_rows_of(reply: dict[str, Any]) -> int:
    return sum(len((reply.get("agenda") or {}).get(part, ())) for part in DAY)


@pytest.mark.parametrize(("route", "outranks"), [("words", True), ("similar", True), ("subject", False)])
def test_a_profile_that_the_message_selected_goes_before_the_days_rows(route: str, outranks: bool) -> None:
    """A profile of the message's own subject binds the answer. One that only a working subject brought does not."""
    packet = _packet(agenda=_agenda(today=6), task_context=_leads(2),
                     domain_profiles=_profiles(_entry("Cooking", COOKING, *WISHES, basis={"route": route})))
    cuts = list(_cuts(packet))
    fits = min(size for size, reply in cuts if _entries_of(reply))
    rows_without_lines = [size for size, reply in cuts if size > fits and _day_rows_of(reply) and not _entries_of(reply)]
    lines_before_rows = [reply for _, reply in cuts if _entries_of(reply) and _day_rows_of(reply) < 6]

    if outranks:
        assert not rows_without_lines, "a reply with room for the profile kept rows of the day instead"
        assert lines_before_rows, "no size made the profile take the room of a row of the day"
        # The rows that gave way are still counted.
        for reply in lines_before_rows:
            assert reply["agenda"]["counts"]["today"] == 6 and reply["agenda"]["cut"]["rows"] == 6 - _day_rows_of(reply)
            assert "agenda" in reply["omitted"]
        # They went only where the rows without their dates did not fit beside the profile either.
        short = {"today": [{key: row[key] for key in ("title", "state", "id")} for row in packet["agenda"]["today"]]}
        for size, reply in cuts:
            if _entries_of(reply) and not _day_rows_of(reply):
                assert recall_fit.text_chars({**reply, "agenda": {**reply["agenda"], **short}}) > size, size
    else:
        assert not lines_before_rows, "a profile that only a working subject brought cost a row of the day"


def _finds_of(reply: dict[str, Any]) -> tuple[int, int]:
    """The found rows that a reply shows, and its leads up to the second."""
    rows = sum(len(entry.get("rows", ())) for entry in (reply.get("records") or {}).get("entries", ()))
    return rows, min(_leads_of(reply), 2)


def _raised_in(reply: dict[str, Any]) -> list[str]:
    return [row["id"] for part in ("today", "overdue", "next_days") for row in reply["agenda"].get(part, ()) if row.get("raise")]


@pytest.mark.parametrize("marked", (False, True), ids=("no row to raise", "rows to raise"))
def test_a_selected_profile_costs_no_found_row_no_early_lead_and_no_row_to_raise(
    monkeypatch: pytest.MonkeyPatch, marked: bool,
) -> None:
    """The profile took the room of a found row that was there, and of a row to raise, together with the rows of the day."""
    block = _agenda(today=3, overdue=3, next_days=2)
    if marked:
        block["raise_rule"] = agenda.RAISE_RULE
        block["today"][0]["raise"] = block["next_days"][0]["raise"] = True
    packet = _packet(agenda=block, records=None if marked else _tastings(6), task_context=_leads(4), stance=_stance(*WISHES),
                     domain_profiles=_profiles(_entry("Cooking", COOKING, *(f"Dish {n} is served warm to all guests." for n in range(9)))))
    sizes = range(2500, 5000, 50)
    found = dict(_cuts(packet, sizes))
    with monkeypatch.context() as patched:
        patched.setattr(recall_fit, "_selected", lambda entry: False)
        without = dict(_cuts(packet, sizes))
    traded = [size for size, reply in found.items() if reply != without[size]]

    assert traded and all(_entries_of(found[size]) and not _entries_of(without[size]) for size in traded)
    for size in traded:
        now, then = _finds_of(found[size]), _finds_of(without[size])
        assert all(here >= there for here, there in zip(now, then, strict=True)), (size, now, then)
    # Also where the profile did not fit beside the rows to raise.
    assert all(_raised_in(reply) == _raised_in(without[size]) for size, reply in found.items())


def _list_line(n: int, row: str | None) -> dict[str, Any]:
    line = {"title": f"Log {n}", "ref": f"evermatter://memory/log-{n}", "kind": "collection"}
    return line | ({"state": {"source": "records", "statement": row, "as_of": "2026-03-01"}} if row else {})


def test_a_list_line_with_a_named_row_outlives_the_rest_of_the_map() -> None:
    """The map is a general list and goes early. A line of it that carries a row the turn named is a find."""
    row = "code: q · entry: The two guests eat no fish."
    items = [_list_line(n, None) for n in range(12)] + [_list_line(12, row)]
    packet = _packet(map={"description": "The map of topics.", "items": items}, task_context=_leads(6))
    replies = [reply for _, reply in _cuts(packet)]
    shown = [[item["title"] for item in (reply.get("map") or {}).get("items", ())] for reply in replies]

    assert any(titles == ["Log 12"] for titles in shown), "no size kept the named row without the general lines"
    assert all("Log 12" in titles for reply, titles in zip(replies, shown, strict=True) if _leads_of(reply) > 2), (
        "a later lead took the room of the named row")
    assert all("map" in reply["omitted"] for reply, titles in zip(replies, shown, strict=True) if len(titles) < 13)
