"""What a recall holds: each general list is chosen by the message (OpenSpec choose-what-a-recall-holds).

An engine puts the lists of the whole vault beside what a message reached: every skill, the map, the day's agenda. Here
each of them keeps only what bears on the message, and one line names the rest with the call that opens it. The choice
reads the released packet and the message alone, so both engines give the same reply, and nothing that the release
withheld can show in it, not even as a count.

A recall without a message and without a focus is the call that opens every list, and it stays as it is.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from . import (
    agenda,
    capabilities,
    context_catalogue,
    recall_summary,
    vault_skills,
    working_set_state,
)

#: The one line that names the lists which the reply leaves out, with the call that opens them.
NOT_SHOWN = "not_shown"

#: The reasons for which a part of a reply is there, the strongest first. What folds first at the ceiling is the last
#: (`recall_fit`). Two reasons of one place weigh the same. An engine puts them on its items as `because.reason`.
RANKS: tuple[tuple[str, ...], ...] = (("named",), ("close",), ("belongs",), ("standing", "due"), ("words",), ("general",))
#: The reasons that say a message reached an item.
_BEARS = frozenset(reason for rank in RANKS[:3] for reason in rank)

#: What the agent does with the agenda's rows in the first reply of a conversation. It stands where the engine's rule on
#: marked rows stood, and every row beside it is a reminder.
REMINDERS = (
    "These are reminders for the person, and no part of the answer: name them once in one line apart from it, also when "
    "they asked about something else. Never in a crisis turn or an autonomous or agent-only session. With "
    "agreed_undated rows, name three items at most, marked ones first. Done or not wanted: set that status. Put off to "
    "a day: write it to deferred_until, or the field the plan's follow_up names for it, and leave the item's date. "
    "\"Not now\" with no day: write nothing."
)
#: The parts of the agenda that are due, which a person is reminded of.
_DUE_PARTS = ("today", "overdue")  # nosemgrep: ep-word-set -- two of the agenda block's own closed part names
#: What the agenda says of itself beside its rows, and what it could not check.
_ABOUT_AGENDA = ("available", "reason", "day", "unchecked")  # nosemgrep: ep-word-set -- closed fields of the agenda block

#: What a limit says of a plan whose items the agenda shows in part, or not at all.
AGENDA_SOME = "The agenda shows only some items of <names>."
AGENDA_NONE = "This reply shows no items of <names>."

#: The blocks that hold what the message reached.
REACHED = ("task_context", "turn_slice", "positions", "standing_rules", "records", "subject_records")  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.


def rank(item: Any, default: str) -> int:
    """The place in `RANKS` of the reason that an item states, or of `default` where it states none."""
    because = item.get("because") if isinstance(item, Mapping) else None
    reason = because.get("reason") if isinstance(because, Mapping) else None
    places = {name: place for place, names in enumerate(RANKS) for name in names}
    return places.get(str(reason), places[default])


def for_call(packet: dict[str, Any], arguments: Mapping[str, Any], vault_root: Path) -> dict[str, Any]:
    """`choose` with what one call gives it."""
    from . import activation_conventions
    from .working_set_runtime import decode_continuity

    message = message_of(arguments)
    if not message or "user_summary" not in packet:
        return packet
    budget = activation_conventions.load_conventions(vault_root).conventions.budget
    return choose(packet, message, first=decode_continuity(arguments.get("continuity")) is None,
                  own_chars=int(budget("skills_turn_max_chars") or 0))


def message_of(arguments: Mapping[str, Any]) -> str:
    """The words that one call asks with: its turn, and the focus of its conversation. Empty for a call that opens all."""
    conversation = arguments.get("conversation")
    focus = conversation.get("focus") if isinstance(conversation, Mapping) else None
    return " ".join(part for part in (str(arguments.get("turn") or "").strip(), str(focus or "").strip()) if part)


def choose(packet: dict[str, Any], message: str, *, first: bool, own_chars: int) -> dict[str, Any]:
    """The released `packet` with only what bears on the `message` of each general list.

    `first` says that the caller holds no earlier recall of this conversation, and `own_chars` bounds the skills that are
    found for the message beside those that the engine named.
    """
    words = _stems(message)
    chosen, left = dict(packet), []
    block = packet.get("skills")
    if isinstance(block, Mapping) and (block.get("items") or block.get("names")):
        own = own_skills(packet, message, own_chars)
        _put(chosen, "skills", _skills(block, own, first=first))
        if not first and known_skills(block) > len(own):
            left.append("the other skills and collections")
    block = packet.get("map")
    if isinstance(block, Mapping) and block.get("items"):
        found = found_in_map(block)
        if len(found) < len(block["items"]):
            _put(chosen, "map", {**block, "items": [block["items"][place] for place in found]} if found else None)
            left.append("the map of topics")
    block = packet.get("agenda")
    if isinstance(block, Mapping):
        alone = not reaches(packet, message)
        kept = _agenda(block, packet, words, first=first, alone=alone)
        _put(chosen, "agenda", kept)
        if _dated(kept) < _dated(block) or _more(block) and not _more(kept):
            left.append("the other items of the agenda")
        if kept is not block and _dated(kept) < _dated(block):
            # The summary counts the whole agenda, and a limit says that the reply holds it. Beside an answer the
            # reminders stand in their block alone, because the summary is what the agent repeats as the answer.
            if line := recall_summary._agenda_line(packet):  # noqa: SLF001
                said = recall_summary._agenda_line(chosen) if alone else ""  # noqa: SLF001
                chosen["user_summary"] = str(chosen.get("user_summary") or "").replace(line, said)
            shows = AGENDA_SOME if shows_items(kept) else AGENDA_NONE
            chosen["limits"] = [agenda_said(limit, shows) for limit in packet.get("limits") or ()]
    unattest(chosen, [name for name in ("skills", "map") if chosen.get(name) != packet.get(name)])
    if left:
        call = capabilities.active_call_text("activate_context", {"response_detail": "full"})
        chosen[NOT_SHOWN] = f"Not shown, because nothing ties them to this message: {_listed(left)}. {call} without a turn opens them."
    follow(chosen, packet, turn=message)
    return chosen


def _put(packet: dict[str, Any], name: str, block: Any) -> None:
    if block:
        packet[name] = block
    else:
        packet.pop(name, None)


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _stems(text: Any) -> set[str]:
    from .working_set_runtime import content_stems

    return set(content_stems(str(text or "")))


def _title(item: Mapping[str, Any]) -> str:
    return str(item.get("title") or item.get("name") or item.get("label") or "")


# --------------------------------------------------------------------------- #
# What the message reached
# --------------------------------------------------------------------------- #


def _found(packet: Mapping[str, Any]) -> Iterator[Mapping[str, Any]]:
    """The leads, positions and collections that the search put beside the message."""
    yield from recall_summary._leads(packet)  # noqa: SLF001
    for entry in (packet.get("records") or {}).get("entries") or ():
        if isinstance(collection := entry.get("collection"), Mapping):
            yield {**collection, "because": entry.get("because"), "named": (entry.get("matched") or {}).get("title")}


def _bears(item: Mapping[str, Any], words: Collection[str]) -> bool:
    """Whether the message reached the item, and did not only stray to it.

    The engine's reason decides. An item without one bears on the message when its title holds a word of it, or its text
    two: a search always gives something, and one ordinary word says nothing.
    """
    if isinstance(because := item.get("because"), Mapping):
        return because.get("reason") in _BEARS
    if item.get("named") or _stems(_title(item)).intersection(words):
        return True
    text = " ".join(str(item.get(key) or "") for key in ("description", "summary", "text"))
    return len(_stems(text).intersection(words)) > 1


def reaches(packet: Mapping[str, Any], message: str) -> bool:
    """Whether the message reached something of its own in memory.

    Where it did not, it may ask about the day or about the saves themselves, in words that no search can know. Then
    what is due and what is unsettled stay in the reply.
    """
    words = _stems(message)
    return bool(found_in_map(packet.get("map"))) or any(_bears(item, words) for item in _found(packet))


# --------------------------------------------------------------------------- #
# The agenda
# --------------------------------------------------------------------------- #


def _agenda(block: Mapping[str, Any], packet: Mapping[str, Any], words: Collection[str], *, first: bool,
            alone: bool) -> Mapping[str, Any] | None:
    """The agenda's rows for this message: those related to it at any time, and the reminders in the first reply.

    A message that reached nothing, which `alone` says, may ask about the day itself. Its first reply holds the whole
    agenda, and a later one what is due, with the counts of the rest. An agenda that could not be read stays and says so.
    """
    if block.get("available", True) is False or "counts" not in block:
        return block
    leads = [item for item in _found(packet) if _bears(item, words)]
    if alone and first:
        return {**block, "raise_rule": REMINDERS} if "raise_rule" in block else block
    titles = [title for item in leads if (title := _title(item))]
    plans = {title.casefold() for title in titles}
    names = [stems for title in titles if (stems := _stems(title))]

    def related(row: Any) -> bool:
        if not isinstance(row, Mapping):
            return False
        held = _stems(row.get("title"))
        return str(row.get("in") or "").casefold() in plans or bool(held.intersection(words)) or any(name <= held for name in names)

    def kept(part: str, row: Any) -> dict[str, Any] | None:
        marked = isinstance(row, Mapping) and bool(row.get("raise"))
        if first and (part in _DUE_PARTS or marked):
            return {**row, "raise": True}
        if related(row) or (alone and part in _DUE_PARTS):
            return {key: value for key, value in row.items() if key != "raise"}
        return None

    short: dict[str, Any] = {key: block[key] for key in _ABOUT_AGENDA if key in block}
    rows = {part: [row for held in block[part] if (row := kept(part, held))]
            for part in agenda.PARTS if isinstance(block.get(part), list)}
    short |= {part: held for part, held in rows.items() if held}
    agreed = block.get(agenda.AGREED_UNDATED)
    if isinstance(agreed, Mapping) and (follow_ups := [row for row in agreed.get("rows") or () if first or related(row)]):
        short[agenda.AGREED_UNDATED] = {"rows": follow_ups, **({"move": agreed["move"]} if first and "move" in agreed else {})}
    if alone:
        # The counts answer for the days that are not here. Agreed follow-ups are never counted without their rule.
        short["counts"] = {name: count for name, count in block["counts"].items() if name != agenda.AGREED_UNDATED}
        return short
    # The counts of a part are of its rows here, because the reply speaks of no other item.
    counts = {part: len(held) for part, held in rows.items() if held}
    if agenda.AGREED_UNDATED in short:
        counts[agenda.AGREED_UNDATED] = len(short[agenda.AGREED_UNDATED]["rows"])
    if not counts:
        return None
    short["counts"] = counts
    if any(row.get("raise") for held in rows.values() for row in held) or (first and agenda.AGREED_UNDATED in short):
        short["raise_rule"] = REMINDERS
    return short


def agenda_said(sentence: str, shows: str) -> str:
    """A limit that says which of a plan's items the agenda shows, for an agenda that `shows` less."""
    whole, _, tail = recall_summary._LIMIT_PLANNING_AGENDA.partition("<names>")  # noqa: SLF001
    before, found, rest = sentence.partition(whole)
    names, ended, after = rest.partition(tail)
    return before + shows.replace("<names>", names) + after if found and ended else sentence


def shows_items(block: Any) -> bool:
    """Whether an agenda shows any item."""
    return bool(_dated(block)) or _more(block)


def _dated(block: Any) -> int:
    """How many rows an agenda shows."""
    if not isinstance(block, Mapping):
        return 0
    return sum(len(block[part]) for part in agenda.PARTS if isinstance(block.get(part), list))


def _more(block: Any) -> bool:
    """Whether an agenda shows a follow-up that the person agreed to."""
    agreed = block.get(agenda.AGREED_UNDATED) if isinstance(block, Mapping) else None
    return isinstance(agreed, Mapping) and bool(agreed.get("rows"))


# --------------------------------------------------------------------------- #
# The map and the skills
# --------------------------------------------------------------------------- #


def found_in_map(block: Any) -> list[int]:
    """The places in the map of the lists whose line carries a row: the message named the list or a value in a row."""
    items = block.get("items") if isinstance(block, Mapping) else None
    return [place for place, item in enumerate(items or ())
            if item.get("kind") == context_catalogue.KIND_COLLECTION
            and (item.get("state") or {}).get("source") == working_set_state.RECORDS]


def own_skills(packet: Mapping[str, Any], message: str, own_chars: int) -> list[dict[str, Any]]:
    """The skills and collections of the catalogue that are about this message, the surest first.

    First those that the engine named for it. Then, within `own_chars`, those whose page the message reached, and those
    that share its words, the most shared first. The first of all comes at any length.
    """
    from .recall_fit import text_chars

    block = packet["skills"]
    own = [dict(item) for item in block.get("turn_items") or () if isinstance(item, Mapping)]
    taken = {(item.get("kind"), item.get("name")) for item in own}
    listed = [item for item in block.get("items") or () if isinstance(item, Mapping)]
    listed += [{"kind": kind, "name": name} for kind, group in _names(block).items() for name in group or ()]
    reached = {ref.partition("#")[0] for name in REACHED for ref in _refs(packet.get(name))}
    words = _stems(message)

    def shared(item: Mapping[str, Any]) -> int:
        return len(words.intersection(_stems(" ".join(str(item.get(key) or "") for key in ("name", "summary", "when")))))

    ranked = sorted(((item.get("ref") in reached, shared(item), item) for item in listed),
                    key=lambda found: found[:2], reverse=True)
    room = own_chars - sum(map(text_chars, own))
    for is_reached, count, item in ranked:
        size = text_chars(item)
        # One skill comes with its whole summary, however long that is.
        if not (is_reached or count) or (size > room and own) or (item.get("kind"), item.get("name")) in taken:
            continue
        taken.add((item.get("kind"), item.get("name")))
        own.append(dict(item))
        room -= size
    return own


def _refs(value: Any) -> list[str]:
    """Every reference that a block's items carry."""
    if isinstance(value, Mapping):
        return [ref for key, held in value.items()
                for ref in ([held] if isinstance(held, str) and key.endswith("ref") else _refs(held))]
    return [ref for item in value for ref in _refs(item)] if isinstance(value, list) else []


def _names(block: Mapping[str, Any]) -> Mapping[str, list[str]]:
    names = block.get("names")
    return names if isinstance(names, Mapping) else {}


def known_skills(block: Mapping[str, Any]) -> int:
    """How many skills and collections the catalogue lists, names or counts."""
    return len(block.get("items") or ()) + sum(len(group or ()) for group in _names(block).values()) + int(block.get("omitted") or 0)


def _skills(block: Mapping[str, Any], own: list[dict[str, Any]], *, first: bool) -> dict[str, Any] | None:
    """The catalogue with the message's own items, and in the first reply the name of every other one.

    A model that sees every name chooses better than any score, so no name is left out of the first reply.
    """
    from .skills_context import _names_advice

    dropped = ("items", "names", "names_advice", "omitted", "generation", "turn_items", "advice")
    short = {key: value for key, value in block.items() if key not in dropped}
    if own:
        short["turn_items"] = own
        if "advice" in block:
            short["advice"] = block["advice"]
    if first:
        shown = {(item.get("kind"), item.get("name")) for item in own}
        names: dict[str, list[str]] = {}
        for kind, name in _every_name(block):
            if (kind, name) not in shown:
                names.setdefault(kind, []).append(name)
        if names:
            short["names"] = names
        if unnamed := int(block.get("omitted") or 0):
            # The engine had no room for these names, and the compact reply keeps no count of its own.
            short["omitted"] = unnamed
            short["note"] = " ".join(filter(None, [str(block.get("note") or ""), f"{unnamed} more are not named here."]))
    if "names" in short or any(not item.get("ref") for item in own):
        short["names_advice"] = block.get("names_advice") or _names_advice()
    return short if own or first or block.get("note") else None


def _every_name(block: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    for item in block.get("items") or ():
        if isinstance(item, Mapping) and item.get("name"):
            yield str(item.get("kind") or vault_skills.KIND_SKILL), str(item["name"])
    for kind, group in _names(block).items():
        for name in group or ():
            yield str(kind), str(name)


# --------------------------------------------------------------------------- #
# What the reply says of itself, for the choice and for the fold
# --------------------------------------------------------------------------- #


def unattest(packet: dict[str, Any], blocks: Iterable[str]) -> None:
    """Take back each claim that the caller holds a block which the reply gives in part, so that a later call reads it again."""
    from . import working_set_runtime

    blocks = list(blocks)
    if isinstance(packet.get("continuity"), str):
        packet["continuity"] = working_set_runtime.without_attestations(packet["continuity"], blocks)
    if "map" in blocks and isinstance(packet.get("generation"), Mapping):
        packet["generation"] = {key: value for key, value in packet["generation"].items() if key != "map_generation"}


def follow(packet: dict[str, Any], released: Mapping[str, Any], *, turn: str) -> None:
    """Keep the next step of `released` only where the blocks that it speaks of are still in `packet`."""
    from . import read_next_action

    action = packet.get("next_action")
    if not isinstance(action, Mapping) or action.get("state") is None:
        return
    if action["state"] == "skill_check" and (packet.get("skills") or {}).get("turn_items"):
        packet["next_action"] = {**action, "say": str(action.get("say") or "").replace(
            read_next_action.SKILLS_LISTED, read_next_action.SKILLS_CHOSEN)}
        return
    lost = [name for name in ("skills", "map", *REACHED, "ambiguity", "anchors", "related")
            if released.get(name) and not packet.get(name)]
    if not lost and packet.get("skills") == released.get("skills"):
        return
    if action["state"] == read_next_action.state(released) != read_next_action.state(packet):
        found = read_next_action.move(packet, turn=turn)
        if found is None:
            del packet["next_action"]
        else:
            packet["next_action"] = found
