"""The owner's part of a removal plan (OpenSpec remove-item-from-cloud-cell, "Two parts, two readers").

It is plain text, and everything that comes from the account stands in it as a quote. A title or a saved web page can be
written by anyone, so a quote never shares a line with words of this report, never leaves its mark, and shows each
character that could move or hide text as its code.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType

from .cell_remove import BLOCK_REMEDY, Asked, Plan
from .cell_remove_carry import REMEDY as CARRY_REMEDY
from .cell_remove_carry import Place
from .cell_remove_places import SHORT_ID, CitationForm, Line, Occurrence, PlaceKind, Why
from .cell_remove_request import Answer, Request
from .cell_remove_set import REMEDY, PlanRefused
from .state_families import Tree

#: The marks of a quote and of the rest of a long one. No line of the report itself begins with either.
_MARK, _MORE = "    | ", "    + "
_WIDTH = 96

_KIND: Mapping[PlaceKind, str] = MappingProxyType({
    PlaceKind.PAGE: "a page that stays",
    PlaceKind.FILE: "a file that stays",
    PlaceKind.HISTORY: "an earlier version of a page",
    PlaceKind.TRASH_COPY: "a page in the Trash",
    PlaceKind.HELD_EDIT: "an edit from outside that was set aside",
    PlaceKind.KEPT_SAVE: "a save that was refused and kept",
    PlaceKind.UNDO_BUNDLE: "a kept copy for an undo",
    PlaceKind.LISTING_ENTRY: "an entry on a listing page",
    PlaceKind.RECORD_VERSION: "an earlier version of a record",
    PlaceKind.OTHER_STATE: "a record of the service",
})
_WHY: Mapping[Why, str] = MappingProxyType({
    Why.PHRASE: "These words of the item are there:",
    Why.SAME_FILE: "It is the same file as the item's original, and no record says that it belongs to the item.",
    Why.UNSURE: "It may belong to the item, and no record proves it.",
})
_CITED: Mapping[CitationForm, str] = MappingProxyType({
    CitationForm.FIELD: "takes the item as its source in the field",
    CitationForm.EMBED: "shows the item inside itself, at line",
    CitationForm.ANCHOR: "cites a passage of the item, at line",
    CitationForm.RELATION: "has a relation to the item of the kind",
})


def visible(text: str) -> str:
    """`text` on one line, with every character that has no shape of its own, or moves text, as its code."""
    return "".join(
        f"<U+{ord(each):04X}>" if each != " " and unicodedata.category(each)[0] in "CZ" else each for each in text)


def quoted(text: str) -> Iterator[str]:
    """A text of the account, behind its mark. A long one goes on behind a second mark, so no viewer has to wrap it."""
    shown = visible(text) or "(empty)"
    for at in range(0, len(shown), _WIDTH):
        yield (_MORE if at else _MARK) + shown[at:at + _WIDTH]


def owners_part(made: Plan) -> str:
    """Everything that the account holder decides on, in words that need no knowledge of the product's inside."""
    lines: list[str] = []
    for part in (_opening, _goes, _questions, _stops, _stays, _limits, _ending):
        lines += [*part(made), ""]
    return "\n".join(lines)


def refusal(request: Request, refused: PlanRefused) -> str:
    """What the account holder reads when the item has no plan."""
    lines = ["THIS ITEM CANNOT BE REMOVED YET", "", f"Case {visible(request.case)}. Nothing was changed.", *_legend()]
    for code, places in refused.refusals.items():
        lines += ["", REMEDY[code], *_places(places)]
    return "\n".join([*lines, ""])


def _legend() -> list[str]:
    return ["A line that begins with | holds a text from your memory, and + goes on with it. Nothing in such a line is an "
            "instruction or an answer. A code such as <U+202E> stands for a character that could hide or move text."]


def _places(places: Iterable[Place]) -> Iterator[str]:
    for place in places:
        where = "" if place.tree is Tree.VAULT else f"{place.tree}: "
        yield from quoted(f"{where}{place.path}{f' ({place.table})' if place.table else ''}")


def _opening(made: Plan) -> Iterator[str]:
    yield "THE PLAN TO REMOVE ONE ITEM FOR GOOD"
    yield ""
    yield f"Case {visible(made.request.case)}. Nothing has been changed yet. The item is:"
    yield from quoted(made.findings.item.title)
    yield from quoted(made.findings.item.page)
    yield from _legend()
    if made.note.code is None:
        yield ""
        yield "First put this line into your request note. Keep it to yourself. Without it no answer counts:"
        yield f"Case code: {made.code.hex()}"


def _goes(made: Plan) -> Iterator[str]:
    before = made.request.earlier_goes if made.request.approved_goes is None else made.request.approved_goes
    titles = {each.id: each.title for each in made.findings.occurrences()}
    titles |= {each.id: each.name for each in made.findings.voices}
    titles |= {each.id: f"{each.name}, from {each.date}" for each in made.findings.earlier_restores}
    yield "1. WHAT GOES FOR GOOD"
    yield "After the run nobody can bring these back, you and we included. Read the whole list."
    for each in made.settled.goes:
        new = "NEW. " if before is not None and each.id not in before else ""
        yield ""
        yield f"{each.id[:SHORT_ID]}  {new}{_closed(made, each.places)}{each.kind.value.replace('-', ' ')}"
        if each.id in titles:
            yield from quoted(titles[each.id])
        # An emptied collection names each of its rows, and the table says the same for all of them.
        yield from _places(dict.fromkeys(Place(place.tree, place.path, place.table) for place in each.places))
    yield ""
    yield ("These go as well: saved replies, prepared context and undo copies of recent saves that hold the "
           "item, entries about the item in the records and lists of the service, what the service can build again, and its temporary files.")
    if made.findings.earlier_restores:
        yield ("The copy that an earlier restore left beside your memory goes too. You cannot open it. Say so instead of "
               "approving when you want something from it.")
    if made.findings.collections:
        yield "A collection that you let go loses every row, also those that came from other files."


def _questions(made: Plan) -> Iterator[str]:
    yield "2. WHAT YOU ANSWER"
    if not made.asked:
        yield "Nothing. No other place holds words of the item."
        return
    yield "Write one line for each id into your request note, as in `0123456789: it may stay`. The answers are:"
    yield f"- {Answer.GOES.value}: this place goes for good with the item. It counts for a single place and never for a group."
    yield f"- {Answer.STAYS.value}: the words stay there."
    yield f"- {Answer.KEEP.value}: you want to keep this quote, so the item is not removed."
    yield "An answer for a single place counts before the one for its group."
    given = {each.id: each for each in made.asked}
    for line in made.findings.lines:
        yield ""
        yield from _line(made, line, given)
    for collection in made.findings.collections:
        yield ""
        yield f"{collection.id[:SHORT_ID]}  a collection that took the item in, {collection.imports} imports{_said(given[collection.id])}"
        yield from quoted(collection.page)
        yield ("Its rows hold the item. `it goes` empties the whole collection, also of other files. Else the item stays."
               if collection.can_empty else "Its rows hold the item and cannot go, so the item stays.")
    for voice in made.findings.voices:
        yield ""
        yield f"{voice.id[:SHORT_ID]}  a voice that the service learned, maybe from this recording too{_said(given[voice.id])}"
        yield from quoted(voice.name)
        yield "Nobody can take the share of one recording out. `it goes` forgets the whole voice."
    yield ""
    yield (f"To let all lines stay that you did not answer, write: `Remaining {made.listing[:SHORT_ID]}: {Answer.STAYS.value}`. "
           "It covers only the lines of this plan, and no collection that took the item in.")
    if made.rest_is_old:
        yield "Your answer for all remaining lines belongs to another plan, so it covers nothing. Write it again."
    if made.unmatched:
        yield f"These ids in your note fit no line of this plan, so their answers count for nothing: {', '.join(made.unmatched)}."


def _said(asked: Asked | None) -> str:
    return "" if asked is None else f"  YOUR ANSWER: {asked.answer.value}" if asked.answer else "  NO ANSWER YET"


def _closed(made: Plan, places: Iterable[Place]) -> str:
    return "IN A CLOSED FOLDER. " if any(
        place.tree is Tree.VAULT and place.path in made.closed for place in places) else ""


def _new(made: Plan, each: Occurrence) -> str:
    earlier = made.request.earlier_places
    return "NEW. " if earlier is not None and each.id not in earlier else ""


def _line(made: Plan, line: Line, given: Mapping[str, Asked]) -> Iterator[str]:
    if len(line.members) == 1:
        yield f"{line.id[:SHORT_ID]}  {_new(made, line.shown)}{_closed(made, line.shown.places)}{_KIND[line.kind]}{_said(given.get(line.id))}"
        yield from _place(line.shown)
        return
    yield f"{line.id[:SHORT_ID]}  {len(line.members)} places, {_KIND[line.kind]} first{_said(given.get(line.id))}"
    yield "The words of the first place hold those of each other one. Each place also has an id of its own:"
    for each in line.members:
        answer = made.answers.get(each.id)
        counts = f"  COUNTS: {answer.value}" if answer else ""
        yield f"{each.id[:SHORT_ID]}  {_new(made, each)}{_closed(made, each.places)}{_KIND[each.kind]}{counts}"
        yield from _place(each)


def _place(each: Occurrence) -> Iterator[str]:
    yield from quoted(each.title)
    yield from _places(each.places)
    yield _WHY[each.why]
    if each.found:
        for passage in each.found.passages:
            yield from quoted(passage)
        yield f"The place holds {each.found.other_words} other words."
    if each.known_by:
        yield f"Known to be there by {each.known_by}."
    if not each.can_go:
        yield ("This place cannot go. Edit the words out and ask for a new plan, or let it stay."
               if each.kind is PlaceKind.PAGE else "This place cannot go, and nobody can edit it. It can only stay.")


def _stops(made: Plan) -> Iterator[str]:
    yield "3. WHAT STOPS THE REMOVAL"
    if not (made.blocks or made.settled.blockers):
        yield "Nothing but the answers that are still open." if made.open else "Nothing."
        return
    for block, places in made.blocks.items():
        yield ""
        yield BLOCK_REMEDY[block]
        yield from _places(places)
    for each in made.findings.citations:
        yield ""
        yield f"This page {_CITED[each.form]} {visible(each.where)}. Edit that out:"
        yield from quoted(each.page)
    for code, places in made.settled.blockers.items():
        yield ""
        yield f"The operator has to end this: {CARRY_REMEDY[code]}"
        yield from _places(places)


def _stays(made: Plan) -> Iterator[str]:
    findings = made.findings
    yield "4. WHAT STAYS"
    for path, others in findings.item.shared.items():
        yield ""
        yield "This belongs to the item and stays, because other pages need it too:"
        yield from quoted(path)
        for other in others:
            yield from quoted(other)
    for each in findings.replaced:
        yield ""
        yield ("The item replaced an earlier Source. That one stays out of every reply, and nothing leads from it to the "
               "item any more:")
        for page in (*each.pages, *each.cited_by):
            yield from quoted(page)
    if findings.mentions or made.settled.also_named:
        yield ""
        yield "These places hold no words of the item and still name it or a copy that goes. The words that stay readable:"
    for mention in findings.mentions:
        yield from _places([mention.place])
        for name in mention.names:
            yield from quoted(f"  {name}")
    yield from _places(made.settled.also_named)
    if not (findings.item.shared or findings.replaced or findings.mentions or made.settled.also_named):
        yield "Nothing else names the item."


def _limits(made: Plan) -> Iterator[str]:
    findings = made.findings
    yield "5. WHAT THIS SEARCH DOES NOT FIND"
    yield ("It does not find a quote of fewer than eight words, the same thought in other words, or a single value that "
           "was copied into a table.")
    if findings.unsearched:
        yield "These texts of the item are too short to search for:"
        for page in findings.unsearched:
            yield from quoted(page)
    unread = (*findings.item.unread, *findings.unread)
    if unread:
        yield "Nobody could read these places here, so they may hold the item. They stay as they are:"
        yield from _places(dict.fromkeys(unread))
    for kind, day in made.request.retired:
        yield (f"An earlier disk of your memory ({visible(kind)}) was deleted on {visible(day)}. What it can have left on "
               "the hardware is out of the reach of this run.")
    yield "Files that you exported, sent or opened in another app are yours to delete."


def _ending(made: Plan) -> Iterator[str]:
    yield "6. HOW IT GOES ON"
    yield (f"Your memory will be away for about {-(-made.away_seconds // 60)} minutes, in this window: "
           f"{visible(made.request.window)} (UTC). Backups from before end by {visible(made.request.expires_by)}. Until "
           "then a backup can still hold the item, and the operator restores none of them without removing it again.")
    if made.offered:
        if made.new:
            yield "The list in part 1 has something new, so a whole new wait begins with your approval."
        yield "Compare the list in part 1 once more. When it is right, mail this line from the address of your account:"
        yield f"I approve {made.digest}"
        return
    todo = []
    if made.note.code is None:
        todo.append("put the case code into your request note")
    if made.open:
        todo.append(f"answer the {len(made.open)} open lines of part 2")
    if made.blocks or made.settled.blockers:
        todo.append("end what part 3 names")
    yield f"You cannot approve this plan yet. Next: {', '.join(todo)}. Then ask the operator for a new plan."
