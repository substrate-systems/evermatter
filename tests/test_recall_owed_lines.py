"""The standing lines and the rows of a recall that folds (OpenSpec choose-what-a-recall-holds).

A folded reply says which of the person's standing lines it lacks, and never claims them in its token. Every case here
folds a released packet with `recall_fit.fit` alone. `test_recall_reply_fits.py` holds the cases of the size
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


def _fit(packet: dict[str, Any], limit: int, **given: Any) -> recall_fit.Fitted:
    """The packet folded to `limit`, for a caller whose every lead opens by its own reference."""
    before = copy.deepcopy(packet)
    fitted = recall_fit.fit(packet, {}, limit, **{"opens": _refs_open(packet)} | given)
    assert packet == before, "the fit changed the packet that it was given"
    return fitted


def _cuts(packet: dict[str, Any], sizes: Iterable[int] = SIZES, **given: Any) -> Iterator[tuple[int, dict[str, Any]]]:
    for size in sizes:
        fitted = _fit(packet, size, **given)
        if size < _size(packet) and recall_fit.text_chars(fitted.reply) <= size:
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


def _named_rows(*collections: str, said: str, bare: Iterable[str] = ()) -> dict[str, Any]:
    """A block with one row in each of these collections, found by its name. A `bare` one has only its heading."""
    row = {"state": "ready", "rows": [{"item": "rice", "note": said}]}
    heading = {"state": "header", "summary": "Read the matches page by page. " * 24}
    return {"about": "Rows.", "omitted": 0, "entries": [
        {**(heading if title in bare else row), "collection": {"title": title, "ref": f"evermatter://memory/{title.lower()}"},
         "matched": {"title": "rice"}, "reached_by": records_digest.ROW_NAME} for title in collections]}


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

    assert fitted.reply["stance"] == {"items": expected}
    assert "stance" not in _omitted(fitted.reply) and "stance_generation" in _names_in_token(fitted.reply)
    # What the delivery records read keeps each line's own reference and its words.
    assert fitted.packet["stance"]["items"] == items


def test_a_profile_entry_names_its_page_once() -> None:
    entry = _entry("Cooking", COOKING, "Cooks for two.",
                   {"categories": ["goal", "habit"], "text": "Eats fish twice a week.", "review_due": "2026-04-01"})
    packet = _packet(domain_profiles=_profiles(entry))
    fitted = _fit(packet, _size(packet) - 1)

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

    assert fitted.cut == () and recall_fit.OMITTED not in fitted.reply
    assert fitted.reply["stance"]["items"] == [{"ref": HOUSE, "lines": list(WISHES)}]
    assert {**fitted.reply, "stance": 0, "domain_profiles": 0} == {**released, "stance": 0, "domain_profiles": 0}


def test_a_reply_that_fits_is_the_released_one() -> None:
    """Nothing is reworded, and nothing is looked up, for a reply that fits as it is."""
    packet = _packet(stance=_stance(*WISHES), domain_profiles=_profiles(
        _entry("Cooking", COOKING, "Cooks for two."),
        category_definitions=[{"category": "preference", "definition": "What the person likes better."}], definitions_omitted=1))

    def never() -> frozenset[str]:
        raise AssertionError("a reply that fits costs no read")

    fitted = recall_fit.fit(packet, {}, _size(packet), opens=never)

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
    for size, reply in _cuts(packet, grows=grows):
        lost = 6 - len(_stance_of(reply))
        gone = [label for label in lines if label not in _entries_of(reply)]
        cut, said = lost + sum(lines[label] for label in gone), _said(reply)
        if "stance" in reply:
            assert reply["stance"]["omitted"] == 3 + lost, size
        else:
            assert "stance" in _omitted(reply), size
        assert ("stance" in _omitted(reply)) == bool(lost), size
        assert ("domain_profiles" in _omitted(reply)) == bool(gone), size
        numbers = [int(word) for word in said.replace(";", " ").replace(".", " ").split() if word.isdigit()]
        assert numbers[0] == cut + 3 and "the list for every chat is full." in said, size
        assert not (cut and grows) or cut in numbers, size
        assert ("max_chars 20000" in said) == (grows and cut > 0), size
        assert (f"{HOUSE}" in said or COOKING in said or GARDEN in said) == (not grows and cut > 0), size
        if _is_whole(said) and cut:
            assert all(label in said for label in gone) and ("every chat" in said.partition(")")[0]) == bool(lost), size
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

    assert fitted.reply["stance"]["omitted"] == 3
    assert not _said(fitted.reply), "the number stands on the block, and nothing was cut"
    plain = _fit(_packet(stance=_stance(*WISHES)), 8000)
    assert set(plain.reply["stance"]) == {"items"}


def test_every_form_of_a_stance_line_shows_when_it_is_due_for_review() -> None:
    """The move says that the check date of a line has passed, and the long form of the line did not say of which."""
    packet = _packet(stance=_stance({"text": WISHES[0], "review_due": "2026-04-01"}, *WISHES[1:]))

    whole, cut = recall_summary.project(packet), _fit(packet, _size(packet) - 1)

    assert whole["stance"]["items"][0] == {"ref": f"{HOUSE}#unit-0", "text": WISHES[0], "review_due": "2026-04-01"}
    assert cut.reply["stance"]["items"][0]["lines"][0] == f"{WISHES[0]} (review due 2026-04-01)"


def test_the_moves_words_for_a_reference_stand_in_its_text() -> None:
    """The fit replaces them in a move that is worded elsewhere."""
    from evermatter import read_next_action

    text = read_next_action.templates("recall", "read_page", "search")["task_read"]

    assert read_next_action.TASK_REF in text
    longest = json.dumps(text.replace(read_next_action.TASK_REF, read_next_action.TASK_REF_MIXED))
    assert len(longest) - 2 <= read_next_action.MAX_CHARS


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


def test_a_cut_entry_says_that_rows_are_missing_and_keeps_its_own_words() -> None:
    first, none = recall_fit._rows(_tastings(6)["entries"][0])

    assert first["summary"] == "Cut to fit: only the first 2 of these rows are here. Tastings 0: 6 rows by date."
    assert len(first["rows"]) == 2 and first["left_out"]["rows"] == 4 and first["truncated"] and first["state"] == "ready"
    assert none["rows"] == [] and none["left_out"]["rows"] == 6 and none["collection"] == first["collection"]


def test_a_row_found_by_its_name_goes_last_and_its_collection_keeps_the_call() -> None:
    """A page search never finds a row, so the call that reads it stands while anything else of the reply can fold."""
    packet = _packet(records=_named_rows("Pantry", said="Long notes. " * 60), stance=_stance(*WISHES))
    shown = set()
    for size, reply in _cuts(packet, range(600, _size(packet), 50)):
        (entry,) = reply["records"]["entries"]
        assert entry["collection"]["title"] == "Pantry", size
        if not entry["rows"]:
            assert reply["next_action"]["args"]["title"] == "rice", size
            assert not _stance_of(reply) and _leads_of(reply) <= 1, size
        shown.add(bool(entry["rows"]))
    assert shown == {True, False}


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
