"""Fold the compact connector reply of a recall to the caller's `max_chars` (OpenSpec choose-what-a-recall-holds).

What a reply holds is chosen by the message first (`recall_choice`). This runs after the choice, on the released packet
alone, and only where the chosen parts are longer than the size that the caller named, or than the ceiling.

Each part then gives way by the reason for which it is there, the weakest reason first, and within one reason the part
that was found last. A part becomes its one line before any stronger part does, and lines leave only after that. The
order does not depend on the size, so a larger size never holds less than a smaller one. The first find and the saving
policy outlive every other part. Where a size does not hold them either, `_Folding.last` takes them in a fixed order too,
so that a reply is never longer than its caller asked and a recall never refuses for lack of room.

Every fold has a known size, so the replies that cannot fit yet are counted and not written (`_Folding.replies`).
"""

from __future__ import annotations

import itertools
import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    agenda,
    capabilities,
    domain_profiles,
    prominence,
    read_next_action,
    recall_choice,
    recall_summary,
    working_set,
)

_log = logging.getLogger(__name__)

#: The reply's field that names each block the fold cut, in part or whole.
OMITTED = "omitted"

_POLICY, _RULES, _LEADS, _STANCE, _PROFILES = "capture_policy", "standing_rules", "task_context", "stance", "domain_profiles"
_ROWS = ("records", "subject_records")
#: The reason of a part that states none, by its block. A block that is not here is a general one.
_REASONS: Mapping[str, str] = {  # nosemgrep: ep-word-dict -- closed wire fields of the activation reply.
    "ambiguity": "named", "anchors": "named", "records": "belongs", "subject_records": "belongs", "positions": "belongs",
    _POLICY: "standing", _RULES: "standing", _STANCE: "standing", _PROFILES: "standing", "relevant_due_refs": "due",
    _LEADS: "words", "turn_slice": "words", "skills": "words",
    # Each of these comes once, and one that left goes out again with a later reply.
    "vocabulary_delta": "due", "episode_due": "due", "learning": "due",
}
_GENERAL = len(recall_choice.RANKS) - 1
#: The blocks in the order of what was found first. The others follow in the order of the packet.
_FOUND_FIRST = (_POLICY, _RULES, "ambiguity", "anchors", "records", _LEADS, "turn_slice", "subject_records", "positions", "map",
                "agenda", "skills", _PROFILES, _STANCE)
#: The blocks that hold what this message reached, in the order of which one holds the first find.
_REACHED = (_LEADS, "turn_slice", "records", "subject_records", "positions", _RULES, "anchors", "ambiguity")
#: The fields that no fold cuts: they carry identity, permissions, recovery and exact status. `later_turns` comes with the
#: first reply of a conversation alone, and the token of that reply tells the engine not to send it again.
_STATUS = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "user_summary", "limits", "next_action", "intent_resolution", "abstained", "abstention", "capture_scopes",
    "pending_write_refs", "unsettled_writes", "served_context_id", "continuity", "notice", "later_turns",
    recall_choice.NOT_SHOWN,
})
#: The lists whose items fold one by one.
_LISTS: Mapping[str, tuple[str, ...]] = {
    **recall_summary._BLOCK_ITEM_LISTS, "records": ("entries",), "subject_records": ("entries",),  # noqa: SLF001
}
#: What an item keeps as its one line: what it is, how to open it, and the marks that change how far to trust it.
_LINE = (  # nosemgrep: ep-word-set -- closed item fields of the activation reply.
    "title", "name", "label", "ref", "read_ref", "page_ref", "kind", "state", "status", "date", "current", "successor_ref",
    "replaced", "collection_profile", "collection_read_tool", "domain", "id", "raise", "because",
)
#: What the agenda keeps as its one line, and its lists of rows.
_AGENDA_COUNTS = ("available", "reason", "day", "counts", "cut", "unchecked")  # nosemgrep: ep-word-set -- closed fields of the agenda block.
_AGENDA_LISTS = (*agenda.PARTS, agenda.ENDED)
#: How many rows make the first short form of a collection: the next one is its heading with the call that reads it.
_FEW = 2

_SAYS_CUT = "This reply was cut to fit."
_LIMIT_CUT = "This reply was cut to fit max_chars. What `omitted` names may still be in memory: "
_LIMIT_CUT_GROW = "ask again with a larger max_chars, or use search_memory."
_LIMIT_CUT_FULL = "ask again with response_detail='full', or use search_memory for it."
_LIMIT_LINES = "An item that shows only its title and ref has more to read: open it with read_page."
_LIMIT_ROWS = "Records rows were left out, and search_memory finds no rows: check query_records before saying what the person has, bought or planned."
#: What a recall that was incomplete says of its rows: where `_LIMIT_ROWS` says more, these go.
_INCOMPLETE_ROWS = tuple(
    sentence.partition("<names>")[0]
    for sentence in (recall_summary._LIMIT_INCOMPLETE_RECORDS, recall_summary._LIMIT_INCOMPLETE_RECORDS_WORDS,  # noqa: SLF001
                     recall_summary._LIMIT_INCOMPLETE_BEYOND_RECORDS)  # noqa: SLF001
)
#: What a reply says when a rule that the packet held was cut, or when the block's own text no longer says that rules may
#: exist beyond it. A cut block that was checked and is empty has the same name in `omitted`.
_LIMIT_RULES = "Rules in force may exist that this reply does not show: look with response_detail='full' or read_page."
#: How to use a rule, where the block's own text takes the room of the rules.
_RULES_USE = "Rules in force on the pages this turn reached: apply only one that settles the question, and name its title and date."
_RULES_UNCHECKED = " Say that a later change to a rule may not be shown."
_SHORT_LEADS = "Memory found <n>."
_SHORT_LIMIT = "More may still be in memory."
#: The same after a recall that was incomplete, where the fold itself cut no rows.
_SHORT_LIMIT_ROWS = "More may still be in memory: check query_records before saying what the person has, bought or planned."
_SHORT_RESET = "Discard the skills and approaches you hold. "
_RESET, _AMBIGUOUS, _METHOD, _SKILLS = "method_reset", "ambiguous", "method_selected", "skill_check"
#: How the engine's summary of an ambiguous message ends, although the choices stand in a block of their own.
_CHOICES, _CHOICES_HERE = ", and next_action lists the choices", ", and this reply lists the choices"
_CHOICES_SOME = ", and this reply lists some of the choices"
#: How the engine's summary tells the agent to use the leads that it counts.
_OPEN = (recall_summary._SUMMARY_OPEN_IT, recall_summary._SUMMARY_OPEN_ONE)  # noqa: SLF001
#: Where the rest of the policy is: this same recall in full, when the engine's packet holds it. It rides on every short
#: reply, so it names the argument only.
_POLICY_REST = " Rest: response_detail='full'."
#: How a reply calls the standing lines that are of no single subject, and why some of them never come.
_EVERY_CHAT = "every chat"
_STANCE_FULL = "the list for every chat is full."

#: The blocks whose items a move tells the agent to use. A move that this does not name stands on its own.
_MOVE_BLOCKS: Mapping[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- closed states of the read-next-action contract.
    _SKILLS: ("skills",), "task_read": ("task_context",), _METHOD: ("task_context",),
    "review_due": ("stance",), _AMBIGUOUS: ("ambiguity", "anchors"), "related": ("related",),
}


class Fitted(NamedTuple):
    """A reply within its size, and the released packet less what the reply left out.

    `packet` is what the delivery records read, so that nothing cut counts as delivered. `cut` names each block that
    the reply holds in part or not at all. `bare` says that not even the saving policy found room. `shortened` says that the reply is not the released one, also where only its
    words are shorter or only names of lists left it, which `cut` does not tell.
    """

    packet: dict[str, Any]
    reply: dict[str, Any]
    cut: tuple[str, ...] = ()
    shortened: bool = False
    bare: bool = False


def text_chars(reply: Any, most: float = math.inf) -> int:
    """Characters of the JSON text that the connector sends for `reply`: keys and escapes included.

    The tool writes it, and the transport writes it again when it adds a line (`authorization_transport`). The two spell
    some numbers differently, so the longer text counts. Above `most` the first text alone settles it.
    """
    from fastmcp.tools.base import default_serializer

    rewritten = len(json.dumps(reply, ensure_ascii=False, separators=(",", ":"), default=str))
    return rewritten if rewritten > most else max(len(default_serializer(reply)), rewritten)


def added_chars(add: Callable[[dict[str, Any]], Any]) -> int:
    """Characters that `add` puts on a recall reply after the fit."""
    # A fitted summary ends with the vault in brackets, so a line that is added to it brings its own full stop.
    probe = {"user_summary": "(a)"}
    return text_chars(add(probe)) - text_chars(probe)


def fit(
    packet: dict[str, Any], appended: Mapping[str, Any], limit: float, *,
    opens: Callable[[], Collection[str]] = frozenset, grows: bool = True, policy_in_full: bool = True,
) -> Fitted:
    """The compact reply of the chosen `packet` with the seam's `appended` fields, within `limit` characters.

    `opens` finds the leads whose `ref` opens their page, and a reply that fits never asks. `grows` says whether the
    caller could ask for more characters, and `policy_in_full` whether this call in full detail returns the saving
    policy. The shortest reply is a summary and a next step of some 200 characters, whatever the packet holds.
    """
    # The short words lose nothing, so they come before any fold, and a reply that they make fit was not cut.
    for form in (packet, _worded(packet)):
        reply = recall_summary.project(form) | dict(appended)
        if text_chars(reply) <= limit:
            return Fitted(packet, reply, shortened=form is not packet)
    # The names of lists are the first to go, before a limit, a row or a lead. They return where the room is left.
    bare = recall_summary.without_lists(packet)
    work = _Folding(bare, reply, dict(appended), opens=opens(), grows=grows, policy_in_full=policy_in_full)
    for best in work.replies(limit):
        if text_chars(best.reply, limit) <= limit:
            break
    if bare is not packet:
        for sentence in (recall_summary._LIMIT_WORDS_UNSHOWN, recall_summary._SUMMARY_WORDS_UNSHOWN):  # noqa: SLF001
            named = recall_summary.reworded(best.reply, sentence, bare, packet)
            best = best._replace(reply=named) if text_chars(named) <= limit else best
    return best


class _Part(NamedTuple):
    """One thing that folds as a whole: an item of a list, or a block or a field of it without one."""

    block: str
    key: str
    place: int
    #: The place of its reason in `recall_choice.RANKS`.
    rank: int
    #: Its shorter forms, the longest first: the last is its one line. None for one that only leaves.
    shorter: tuple[Any, ...] = ()
    #: Whether it may leave, after its one line.
    leaves: bool = True
    #: Whether it only says that the caller holds the thing already.
    held: bool = False


#: How many characters the words of a reply about its own cut can save beyond what its folded parts save: the rule on
#: reminders, the advice on a list of skills, a next step that a shorter one replaces. A reply within this many characters
#: of the size is written, to know its length.
_WORDS_SAVE = 1200
#: The steps after every fold, the first being the short words of the status (`_Folding.last`).
_SHORT, _NO_LISTS, _ONE_LIMIT, _NO_POLICY, _NO_TOKEN, _FIND_ALONE, _BARE = range(1, 8)
#: What a reply still holds beside its first find in the step `_FIND_ALONE`.
_AT_LAST = ("user_summary", "limits", "next_action", "intent_resolution", "abstained")  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.


class _Folding:
    """The replies of one packet, each with one fold more than the one before."""

    def __init__(
        self, packet: dict[str, Any], uncut: Mapping[str, Any], appended: dict[str, Any], *,
        opens: Collection[str], grows: bool, policy_in_full: bool,
    ) -> None:
        self.packet, self.appended, self.opens, self.grows = packet, appended, opens, grows
        # Only blocks that the reply carries: one that the projection already left out is not a cut.
        named = [name for name in uncut if name in packet and name not in _STATUS]
        rest = _POLICY_REST if policy_in_full else ""
        self.parts = [part for name in named for part in _parts(name, packet[name], rest)]
        first = next((part for name in _REACHED for part in self.parts
                      if part.block == name and part.key in (*_LISTS.get(name, ()), "")), None)
        if first is not None:
            # What the search found first answers the message, whatever its reason says, and it never leaves.
            self.parts[self.parts.index(first)] = first._replace(rank=0, leaves=False)
        #: How far each part is folded: 0 for whole, then its shorter forms, then `_gone`.
        self.at: dict[tuple[str, str, int], int] = {}
        self.first = first
        #: How many steps after every fold this reply takes.
        self.last = 0

    @property
    def short(self) -> bool:
        return self.last >= _SHORT

    def replies(self, limit: float = math.inf) -> Iterator[Fitted]:
        """Each reply from the whole one to the shortest, less those that are surely longer than `limit`.

        A skipped reply is one whose parts alone are too long by more than the words around them can save. So the first
        reply that fits does not depend on what was skipped, and a larger size never stops later than a smaller one.
        """
        best = self._compose()
        yield best
        size = text_chars(best.reply) if limit < math.inf else 0
        for part, level in self._folds():
            size -= _sent_chars(part, self.packet, self._level(part)) - _sent_chars(part, self.packet, level)
            self.at[part[:3]] = level
            if size <= limit + _WORDS_SAVE:
                yield self._compose()
        for step in range(_SHORT, _BARE + 1):
            self.last = step
            yield self._compose()

    def _folds(self) -> Iterator[tuple[_Part, int]]:
        """Each fold in its order. Nothing here depends on the size, or a larger reply could hold less."""
        order = {name: place for place, name in enumerate(dict.fromkeys((*_FOUND_FIRST, *self.packet)))}
        later = sorted(self.parts, key=lambda part: (part.place, order[part.block], part.key), reverse=True)

        def of(rank: int) -> list[_Part]:
            return [part for part in later if part.rank == rank]

        for rank in range(_GENERAL, 0, -1):
            for part in of(rank):
                yield from ((part, level) for level in range(1, len(part.shorter) + 1))
                if rank == _GENERAL and part.leaves:
                    yield part, _gone(part)
        for rank in range(_GENERAL - 1, 0, -1):
            yield from ((part, _gone(part)) for part in of(rank) if part.leaves)
        for part in of(0):
            yield from ((part, level) for level in range(1, len(part.shorter) + 1))
        yield from ((part, _gone(part)) for part in of(0) if part.leaves)

    def _level(self, part: _Part) -> int:
        return self.at.get(part[:3], 0)

    def _is_gone(self, part: _Part) -> bool:
        return self._level(part) > len(part.shorter)

    def _of(self, name: str, key: str | None = None) -> list[_Part]:
        return [part for part in self.parts if part.block == name and key in (None, part.key)]

    def _compose(self) -> Fitted:
        # The text on how to use a rule, the meanings of categories and a profile that the caller holds already are
        # nothing that was left out of memory.
        cut = list(dict.fromkeys(part.block for part in self.parts
                                 if self._level(part) and part.key not in ("about", "category_definitions") and not part.held))
        trimmed: dict[str, Any] = {}
        for name, value in self.packet.items():
            kept = self._kept(name, value)
            if kept is not None or value is None:
                trimmed[name] = kept
        appended = {key: value for key, value in self.appended.items() if not (key == "update_notice" and self.short)}
        if self.last >= _NO_LISTS:
            self._leave(trimmed, cut)
        # The policy is no part of memory: `omitted` names it, and the token leaves the rest of it owed.
        recall_choice.unattest(trimmed, cut)
        if self.short or set(cut) - {_POLICY}:
            self._say(trimmed, cut)
        if self.last < _ONE_LIMIT and self._hides_rules():
            trimmed["limits"] = [*(trimmed.get("limits") or ()), _LIMIT_RULES]
        named = {OMITTED: cut} if cut else {}
        if self.last == _BARE:
            named, appended = {}, {}
        # The short words stand in the reply alone: the delivery records read each line's own reference, and each lead's path.
        return Fitted(trimmed, recall_summary.project(_worded(trimmed, self.opens)) | named | appended, tuple(cut),
                      shortened=True, bare=self.last >= _NO_POLICY)

    def _leave(self, trimmed: dict[str, Any], cut: list[str]) -> None:
        """Take out what leaves only where every part is folded and the reply is still too long.

        First the lines that only name lists, then the policy with its exceptions, then the token with what its holder
        would not get again, then all but the first find, and that one last. What left the token is owed to the next reply.
        """
        gone = {recall_choice.NOT_SHOWN}
        if not any((trimmed.get("skills") or {}).get(key) for key in ("items", "turn_items")):
            gone.add("skills")
        if self.last >= _NO_POLICY:
            gone |= {_POLICY, "capture_scopes"}
        if self.last >= _NO_TOKEN:
            gone |= {"continuity", "later_turns"}
        if self.last >= _FIND_ALONE:
            held = self.first.block if self.first is not None and self.last == _FIND_ALONE else None
            gone |= {name for name in trimmed if name not in _AT_LAST and name != held}
        if self.last == _BARE:
            gone |= {"intent_resolution", "abstained"}
        for name in gone:
            if name in trimmed:
                del trimmed[name]
                if name not in _STATUS and name not in cut:
                    cut.append(name)

    # ------------------------------------------------------------------- what is left of a block

    def _kept(self, name: str, block: Any) -> Any:
        """What is left of a field of the packet; None for a block that is gone."""
        parts = self._of(name)
        if not any(map(self._level, parts)):
            return block
        if name == "agenda":
            return self._agenda(block)
        if name == _PROFILES:
            return self._profiles(block)
        whole = [part for part in parts if part.key == ""]
        if whole and not isinstance(block, list):
            part = whole[0]
            return None if self._is_gone(part) else part.shorter[self._level(part) - 1]
        if isinstance(block, list):
            return self._items(block, parts) or None
        lists = _LISTS.get(name, ())
        short = {key: value for key, value in block.items() if key != "generation"}
        gone = 0
        for key in dict.fromkeys(part.key for part in parts):
            held = [part for part in parts if part.key == key]
            if key in lists:
                short[key] = self._items(block[key], held)
                gone += len(block[key]) - len(short[key])
            elif self._is_gone(held[0]):
                gone += name == "skills" and sum(map(len, block[key].values()))
                del short[key]
            elif self._level(held[0]):
                short[key] = held[0].shorter[self._level(held[0]) - 1]
        if (items := [part for part in parts if part.key != "about"]) and all(map(self._is_gone, items)) and name != "skills":
            return None
        if name == "skills":
            return self._skills(short, gone)
        if gone and (type(block.get("omitted")) is int or name in (_STANCE, *_ROWS)):
            # The block's own count of what it lacks.
            short["omitted"] = int(block.get("omitted") or 0) + gone
        if name in _ROWS and "state" in block:
            short["state"] = "partial"
        return short

    def _items(self, items: Sequence[Any], parts: Sequence[_Part]) -> list[Any]:
        level = {part.place: part for part in parts}
        kept = []
        for place, item in enumerate(items):
            part = level.get(place)
            if part is None or not (at := self._level(part)):
                kept.append(item)
            elif at <= len(part.shorter):
                kept.append(part.shorter[at - 1])
        return kept

    def _skills(self, short: dict[str, Any], gone: int) -> dict[str, Any] | None:
        """The catalogue with the skills that are left, and the rest as a count with the calls that list or find them."""
        if gone:
            whole = capabilities.active_call_text("activate_context", {"response_detail": "full"})
            one = capabilities.active_call_text("search_memory", {"query": "<task>"})
            short["note"] = " ".join(filter(None, [
                str(short.get("note") or ""), f"{gone} more skills and collections not listed: {whole} without a turn lists them, {one} finds one."]))
        if not any(short.get(key) for key in ("items", "turn_items", "names")):
            short.pop("names_advice", None)
            short.pop("advice", None)
        return {key: value for key, value in short.items() if value != []}

    def _agenda(self, block: Mapping[str, Any]) -> dict[str, Any]:
        """The agenda with the rows that are left. Its counts stay, and say with `cut` how many it does not show."""
        short, rows = dict(block), 0
        for name in _AGENDA_LISTS:
            if isinstance(block.get(name), list):
                short[name] = self._items(block[name], self._of("agenda", name))
                rows += len(block[name]) - len(short[name])
                if not short[name]:
                    del short[name]
        if isinstance(part := block.get(agenda.AGREED_UNDATED), Mapping) and part.get("rows"):
            held = self._items(part["rows"], self._of("agenda", agenda.AGREED_UNDATED))
            if held:
                short[agenda.AGREED_UNDATED] = _fewer_follow_ups(part, held, self._of("agenda", agenda.AGREED_UNDATED), self._is_gone)
            else:
                # Agreed follow-ups are never counted without the rule on when to stay silent of them.
                del short[agenda.AGREED_UNDATED]
                short["counts"] = {name: count for name, count in (block.get("counts") or {}).items() if name != agenda.AGREED_UNDATED}
        if rows:
            short["cut"] = {**(block.get("cut") or {}), "rows": int((block.get("cut") or {}).get("rows") or 0) + rows}
        shown = [row for name in agenda.PARTS for row in short.get(name) or ()]
        if agenda.AGREED_UNDATED not in short and not any(isinstance(row, Mapping) and row.get("raise") for row in shown):
            short.pop("raise_rule", None)
        return short if shown or agenda.AGREED_UNDATED in short else {key: short[key] for key in _AGENDA_COUNTS if key in short}

    def _profiles(self, block: Mapping[str, Any]) -> dict[str, Any] | None:
        """The profiles that are left, and each one that folded to its name in `omitted`."""
        entries = {part.place: part for part in self._of(_PROFILES, "profiles")}
        profiles = block.get("profiles") or []
        held = [entry for place, entry in enumerate(profiles) if place not in entries or not self._level(entries[place])]
        lined = [part.shorter[0] for part in entries.values() if self._level(part) and not self._is_gone(part)]
        if not held and not lined:
            return None
        short = {**block, "profiles": held}
        if lined:
            short["omitted"] = [*(block.get("omitted") or ()), *lined]
        meanings = block.get("category_definitions") or []
        part = next(iter(self._of(_PROFILES, "category_definitions")), None)
        used = {category for entry in held for line in entry.get("lines") or () for category in line.get("categories") or ()}
        shown = [] if part is None or self._level(part) else [item for item in meanings if item["category"] in used]
        if len(shown) < len(meanings):
            short["definitions_omitted"] = int(block.get("definitions_omitted") or 0) + len(meanings) - len(shown)
            short["category_definitions"] = shown
            if not shown:
                del short["category_definitions"]
        return short

    # ------------------------------------------------------------------- what the reply says of itself

    def _hides_rules(self) -> bool:
        """Whether rules may exist that the reply neither shows nor speaks of in the block's own text."""
        if any(map(self._level, self._of(_RULES, "items"))):
            return True
        if not any(map(self._level, self._of(_RULES, "about"))):
            return False
        block = self.packet[_RULES]
        return bool(block.get("state") not in ("ready", "empty") or block.get("overflow_refs") or block.get("omitted"))

    def _missing(self) -> list[str]:
        """The sentence that counts the standing lines which the reply lacks; nothing where it lacks none."""
        block = self.packet.get(_STANCE) if self._of(_STANCE) else None
        lines = [block["items"][part.place] for part in self._of(_STANCE) if self._level(part)] if block else []
        entries = [self.packet[_PROFILES]["profiles"][part.place] for part in self._of(_PROFILES, "profiles") if self._level(part)]
        gone = [*lines, *(line for entry in entries for line in entry.get("lines") or ())]
        bound = int(block.get("omitted") or 0) if block else 0
        if not (gone or bound):
            return []
        subjects = ", ".join([*(str(entry["label"]) for entry in entries if entry.get("lines")), *([_EVERY_CHAT] if lines else [])])
        pages = [] if self.grows else list(dict.fromkeys(_page(line) for line in gone))
        return [_lines_missing(len(gone), bound, subjects, pages, short=self.short)]

    def _say(self, trimmed: dict[str, Any], cut: list[str]) -> None:
        """Say in the summary, the limits and the next step that the reply was cut, and nothing that is no longer so."""
        from . import serving_vault

        suffix = serving_vault.summary_suffix(mark_read_only=True)
        rows = [_LIMIT_ROWS] if any(name in cut for name in _ROWS) else []
        summary = str(trimmed.get("user_summary") or "").removesuffix(suffix).strip()
        if line := recall_summary._agenda_line(self.packet):  # noqa: SLF001 - the summary counts the agenda that stays
            summary = summary.replace(line.strip(), recall_summary._agenda_line(trimmed).strip())  # noqa: SLF001
        if self.short and (leads := len(recall_summary._leads(self.packet))):  # noqa: SLF001
            # The leads carry their titles. That nothing matched, or was searched, the reply shows nowhere else.
            summary = _SHORT_LEADS.replace("<n>", f"{leads} lead{'s' * (leads > 1)}")
        if not any(item.get("collection_profile") != "planning" for item in recall_summary._leads(trimmed)):  # noqa: SLF001
            for sentence in _OPEN:  # the reply names no page to open
                summary = summary.replace(sentence, "")
        summary = summary.replace(_CHOICES, self._choices(trimmed))
        said = trimmed.get("limits") or ()
        if self.short:
            # What sends the agent to the rows stays, whoever cut them, and that the leads can be older than the vault.
            older = [sentence for sentence in said if sentence == recall_summary._LIMIT_STALE]  # noqa: SLF001
            asked = [sentence for sentence in said if "query_records" in sentence]
            named = [sentence for sentence in asked if not sentence.startswith(_INCOMPLETE_ROWS)]
            limits = [_SHORT_LIMIT if rows or named == asked else _SHORT_LIMIT_ROWS, *older, *self._missing(), *rows, *named]
            if self.last >= _ONE_LIMIT:
                limits = [_SHORT_LIMIT_ROWS if rows or asked else _SHORT_LIMIT]
        else:
            lined = any(part.key in _LISTS.get(part.block, ("",)) and part.block not in (*_ROWS, _PROFILES) and part.shorter
                        and self._level(part) and not self._is_gone(part) for part in self.parts)
            limits = [_LIMIT_CUT + (_LIMIT_CUT_GROW if self.grows else _LIMIT_CUT_FULL), *([_LIMIT_LINES] if lined else []),
                      *self._missing(), *rows]
            # The first sentence says that not all fitted, and the second covers the rows of an incomplete recall.
            covered = (recall_summary._LIMIT_DID_NOT_FIT, *(_INCOMPLETE_ROWS if rows else ()))  # noqa: SLF001
            shows = recall_choice.AGENDA_SOME if recall_choice.shows_items(trimmed.get("agenda")) else recall_choice.AGENDA_NONE
            limits += [recall_choice.agenda_said(sentence, shows) if "agenda" in cut else sentence
                       for sentence in said if not sentence.startswith(covered)]
        trimmed["user_summary"] = f"{summary} {_SAYS_CUT}".strip() + f" {suffix}"
        trimmed["limits"] = limits
        if self.last == _BARE:
            trimmed["user_summary"] = f"{summary if leads else ''} {_SAYS_CUT}".strip()
            del trimmed["limits"]
            trimmed["next_action"] = self._move({**trimmed, "next_action": {}})
            return
        if entry := self._unread(trimmed):
            args = {"action": "find_title", "title": entry["matched"]["title"], "collection": entry["collection"]["ref"]}
            from .records_digest import Cut

            move = read_next_action.move(self.packet, records=[Cut(entry["collection"]["title"], args)])
            if move and move["state"] == read_next_action.RECORDS_QUERY:
                trimmed["next_action"] = move
        if isinstance(trimmed.get("next_action"), Mapping):
            trimmed["next_action"] = self._move(trimmed)

    def _unread(self, trimmed: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """The collection to read next for a name of the message, where the reply shows no row under that name."""
        was, now = ([entry for entry in (packet.get("records") or {}).get("entries") or () if (entry.get("matched") or {}).get("title")]
                    for packet in (self.packet, trimmed))
        return was[0] if was and not any(entry.get("rows") for entry in now) else None

    def _choices(self, trimmed: Mapping[str, Any]) -> str:
        """Where the choices of an ambiguous message are, in the words of the summary; nothing when the reply holds none."""
        # `anchors` repeats the choices that `ambiguity` lists, so the first of the two that has any is the whole list.
        listed = [(len(self.packet.get(name) or ()), len(trimmed.get(name) or ())) for name in _MOVE_BLOCKS[_AMBIGUOUS]]
        if not any(held for _, held in listed):
            return ""
        return _CHOICES_HERE if next(held == found for found, held in listed if found) else _CHOICES_SOME

    def _move(self, trimmed: dict[str, Any]) -> dict[str, Any]:
        """The next step for what the reply still holds."""
        released = trimmed["next_action"]
        if released.get("state") == read_next_action.RECORDS_QUERY and "title" in (released.get("args") or {}):
            return dict(released)
        if self.short and released.get("state") == _AMBIGUOUS and not _points_nowhere(released, trimmed):
            tool = capabilities.active_spell_call("activate_context", {})[0]
            chosen = {"tool": tool, "say": f"Call {tool} again with `anchor` set to the ref you mean."}
        elif self.short:
            chosen = self._again()
        elif not _points_nowhere(released, trimmed):
            chosen = dict(released)
        else:
            try:
                chosen = read_next_action.move(trimmed)
            except ValueError:
                chosen = None
            if chosen is None or _points_nowhere(chosen, trimmed):
                chosen = self._again()
        # The projection says it first while the block that asks for it stays; the move of its own state says it too.
        resets = _resets(self.packet) or released.get("state") == _RESET
        if resets and not _resets(trimmed) and chosen.get("state") != _RESET:
            chosen["say"] = _SHORT_RESET + chosen["say"]
        return chosen

    def _again(self) -> dict[str, Any]:
        command = "activate_context" if self.grows else "search_memory"
        tool = capabilities.active_spell_call(command, {})[0]
        if self.short:
            return {"tool": tool, "say": "Ask again with more max_chars." if self.grows else f"Search with {tool}."}
        call = capabilities.active_call_text(command, {})
        say = (f"Call {call} again with the same turn and a larger max_chars for what this reply left out." if self.grows
               else f"Use {call} for what this reply left out.")
        return {"state": "reply_cut", "tool": tool, "say": say}


# --------------------------------------------------------------------------- #
# The parts and their shorter forms
# --------------------------------------------------------------------------- #


def _gone(part: _Part) -> int:
    return len(part.shorter) + 1


def _parts(name: str, block: Any, rest: str) -> list[_Part]:
    """The parts of one block, each with its rank and its shorter forms. `rest` ends the shorter forms of the policy."""
    reason = _REASONS.get(name, "general")
    if name == _POLICY:
        return [_Part(name, "", 0, recall_choice.rank(block, reason), _policy(block, rest), leaves=False)]
    if isinstance(block, list):
        return [_Part(name, "", place, recall_choice.rank(item, reason), _line(item)) for place, item in enumerate(block)]
    if not isinstance(block, Mapping):
        return [_Part(name, "", 0, _GENERAL)]
    if name == "agenda":
        return _agenda_parts(block)
    found = set(recall_choice.found_in_map(block)) if name == "map" else ()
    parts = []
    for key in _LISTS.get(name, ()):
        for place, item in enumerate(block[key] if isinstance(block.get(key), list) else ()):
            held = name == _PROFILES and not item.get("lines")
            why = "belongs" if place in found or (name == _PROFILES and _selected(item)) else reason
            if name in _ROWS and (item.get("matched") or {}).get("title"):
                why = "named"
            elif held or name == "skills" and key == "items":
                why = "general"
            shorter = _rows(item) if name in _ROWS else _profile(item) if name == _PROFILES else _line(item)
            parts.append(_Part(name, key, place, recall_choice.rank(item, why), shorter, held=held))
    if name == _LEADS and (block.get("methods") or {}).get("items"):
        # The leads are read by the owner's approaches for the task, all as one part.
        parts.append(_Part(name, "methods", 0, recall_choice.RANKS.index(("close",))))
    if name == "skills" and block.get("names"):
        parts.append(_Part(name, "names", 0, _GENERAL))
    if name == _PROFILES and block.get("category_definitions"):
        parts.append(_Part(name, "category_definitions", 0, _GENERAL))
    if name == _RULES:
        if block.get("about"):
            # No rule is in force, or none could be read: the text on how to use a rule has none to serve. Every other field
            # stays, an empty one too, because "none" and "not checked" must not look like a missing field.
            use = _RULES_USE + (_RULES_UNCHECKED if block.get("supersession") == "unchecked" else "")
            shorter = (use,) if parts and len(use) < len(str(block["about"])) else ()
            if shorter or not parts:
                parts.append(_Part(name, "about", 0, _GENERAL, shorter, leaves=not parts))
        return parts
    return parts or [_Part(name, "", 0, recall_choice.rank(block, reason))]


def _agenda_parts(block: Mapping[str, Any]) -> list[_Part]:
    parts = []
    for key in _AGENDA_LISTS:
        for place, row in enumerate(block[key] if isinstance(block.get(key), list) else ()):
            due = key in ("today", "overdue") or isinstance(row, Mapping) and bool(row.get("raise"))
            parts.append(_Part("agenda", key, place, recall_choice.rank(row, "due" if due else "general"), _line(row)))
    agreed = block.get(agenda.AGREED_UNDATED)
    for place, row in enumerate((agreed.get("rows") if isinstance(agreed, Mapping) else None) or ()):
        parts.append(_Part("agenda", agenda.AGREED_UNDATED, place, recall_choice.rank(row, "due"), _line(row)))
    return parts


def _sent_chars(part: _Part, packet: Mapping[str, Any], level: int) -> int:
    """Characters that a part takes in the reply at one level of its folding, with the comma after it."""
    name, key = part.block, part.key
    block = packet[name]
    if level > len(part.shorter):
        return 0
    if level:
        form = part.shorter[level - 1]
    elif key == "":
        form = block[part.place] if isinstance(block, list) else block
    elif name == "agenda" and key == agenda.AGREED_UNDATED:
        form = block[key]["rows"][part.place]
    else:
        form = block[key][part.place] if key in _LISTS.get(name, _AGENDA_LISTS if name == "agenda" else ()) else block[key]
    if key in _LISTS.get(name, ()) and name not in _ROWS:
        sent = recall_summary.project(_worded({name: {key: [form]}})).get(name) or {}
        return _chars(sent.get(key)) - 1  # the two brackets of its list, less one comma
    return _chars(form) + 1


def _chars(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str))


def _line(item: Any) -> tuple[Any, ...]:
    """The one line of an item: its title with the reference that opens it. None for an item that is no longer than that."""
    if not isinstance(item, Mapping) or not any(item.get(key) for key in ("title", "name", "label")):
        return ()
    short = {key: item[key] for key in _LINE if key in item}
    return (short,) if _chars(short) < _chars(item) else ()


def _rows(entry: Mapping[str, Any]) -> tuple[Any, ...]:
    """The shorter forms of a collection: its first rows, then its heading with the call that reads it."""
    forms: list[Any] = []
    for count in (_FEW, 0):
        short = _first_rows(entry, count)
        if _chars(short) < _chars(forms[-1] if forms else entry):
            forms.append(short)
    return tuple(forms)


def _first_rows(entry: Mapping[str, Any], count: int) -> Mapping[str, Any]:
    """`entry` with the first `count` rows of its own order, and before its own words that only these are here: so what
    it says of the rows, its cautions and its call stand."""
    rows = entry.get("rows") or []
    if len(rows) <= count:
        return entry
    only = f"Cut to fit: only the first {count} of these rows are here." if count else "Cut to fit: none of these rows is here."
    left = entry.get("left_out") or {}
    return {**entry, "rows": rows[:count], "truncated": True, "left_out": {**left, "rows": left.get("rows", 0) + len(rows) - count},
            "summary": f"{only} {entry.get('summary', '')}".strip()}


def _profile(entry: Mapping[str, Any]) -> tuple[Any, ...]:
    """A profile as the block itself names one that it leaves out."""
    lines = entry.get("lines")
    if not lines:
        return ()
    return ({"domain": entry["domain"], "label": entry["label"], "ref": _page(lines[0]), "basis": entry.get("basis")},)


def _policy(block: Mapping[str, Any], rest: str) -> tuple[Any, ...]:
    """The shorter forms of the saving policy. Each names both settings of the owner, and where the rest is."""
    lead = prominence.capture_lead(block["disposition"])
    if setting := block.get("link_acceptance"):
        # A second setting of the owner: without it, "save without asking" would seem to allow accepting relations.
        lead = {**lead, "say": f"{lead['say']} {prominence.link_lead(setting)}"}
    key = prominence.CAPTURE_DURABLE_KEY
    forms = ({name: value for name, value in block.items() if name != prominence.CAPTURE_RULES_KEY},
             {**lead, **({key: block[key]} if key in block else {})}, lead)
    shorter: list[Any] = []
    for form in forms:
        said = {**form, "say": form["say"] + rest}
        if _chars(said) < _chars(shorter[-1] if shorter else block):
            shorter.append(said)
    return tuple(shorter)


def _fewer_follow_ups(part: Mapping[str, Any], held: list[Any], parts: Sequence[_Part], gone: Callable[[_Part], bool]) -> dict[str, Any]:
    """The agreed follow-ups with the rows that are left, and the others in the part's own counts of what it lacks."""
    lost = [part["rows"][each.place] for each in parts if gone(each)]
    short = {**part, "rows": held}
    if not lost:
        return short
    short["more"] = int(part.get("more") or 0) + len(lost)
    # The part names each plan of the rows that it lacks. A ready call for one plan stays, and so does a part that has
    # rows left out and names no plan.
    read = part.get("read") or ({} if part.get("more") else {"plans": {}})
    plans = Counter(row["in"] for row in lost if row.get("in"))
    if plans and isinstance(read.get("plans"), Mapping):
        short["read"] = {**read, "plans": dict(Counter(read["plans"]) + plans)}
    return short


def _selected(entry: Mapping[str, Any]) -> bool:
    """Whether the message itself put the profile in the block, and not a working subject or a profile below it."""
    basis = entry.get("basis")
    # nosemgrep: ep-word-set -- the closed routes of `domain_profiles.Reading.basis_of`.
    return bool(basis) and basis.get("route") not in ("subject", "ancestor")


def _resets(packet: Mapping[str, Any]) -> bool:
    """Whether the packet's own block orders the agent to discard the skills and approaches it holds."""
    block = packet.get("task_context")
    return isinstance(block, Mapping) and bool((block.get("methods") or {}).get("reset"))


def _points_nowhere(action: Mapping[str, Any], trimmed: Mapping[str, Any]) -> bool:
    """Whether the move tells the agent to use an item of a block that the reply no longer holds."""
    def holds(name: str) -> bool:
        block = trimmed.get(name)
        if name == "skills":
            return isinstance(block, Mapping) and bool(block.get("items") or block.get("turn_items"))
        if isinstance(block, Mapping) and action.get("state") == _METHOD:
            return bool((block.get("methods") or {}).get("items"))
        return bool(block) and (isinstance(block, list) or any(block.get(key) for key in (*_LISTS.get(name, ()), "methods")))

    blocks = _MOVE_BLOCKS.get(str(action.get("state")), ())
    return bool(blocks) and not any(holds(name) for name in blocks)


# --------------------------------------------------------------------------- #
# The standing lines
# --------------------------------------------------------------------------- #


def _page(line: Mapping[str, Any]) -> str:
    """The reference of the page that a line stands on."""
    return str(line.get("ref") or "").partition("#")[0]


def _worded(packet: dict[str, Any], opens: Collection[str] | None = None) -> dict[str, Any]:
    """The packet as a reply without much room words it: every line whole, and what stands around the lines shorter.

    Neighbouring lines of one page name it once. With `opens`, a lead whose `ref` opens its page has no `read_ref`.
    """
    def by_page(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"ref": page, "lines": [domain_profiles.line_text(line) for line in run]}
                for page, run in itertools.groupby(lines, key=_page)]

    short = dict(packet)
    if isinstance(block := packet.get(_STANCE), Mapping) and block.get("items"):
        short[_STANCE] = {**block, "items": by_page(block["items"])}
    if isinstance(block := packet.get(_PROFILES), Mapping):
        short[_PROFILES] = {**block, "profiles": [{**entry, "lines": by_page(entry["lines"])} if entry.get("lines") else entry
                                                  for entry in block.get("profiles") or ()]}
        if "about" in block:
            short[_PROFILES]["about"] = domain_profiles.ABOUT_SHORT
    block = packet.get(_LEADS)
    if opens is None or not isinstance(block, Mapping) or not block.get("candidates"):
        return short
    leads = _once(block["candidates"], opens)
    short[_LEADS] = {**block, "candidates": leads}
    paths = sum("read_ref" in lead for lead in leads)
    move = packet.get("next_action")
    if paths < len(leads) and isinstance(move, Mapping):
        named = read_next_action.TASK_REF_MIXED if paths else read_next_action.TASK_REF_ALONE
        short["next_action"] = {**move, "say": move["say"].replace(read_next_action.TASK_REF, named)}
    return short


def _once(leads: list[dict[str, Any]], opens: Collection[str]) -> list[dict[str, Any]]:
    """The leads, each with one reference where that one opens its page."""
    return [{key: value for key, value in lead.items() if key != "read_ref"}
            if lead.get("ref") and (lead["ref"] in opens or lead["ref"] == lead.get("read_ref")) else lead for lead in leads]


def _lines_missing(cut: int, bound: int, subjects: str, pages: Sequence[str], *, short: bool) -> str:
    """How many standing lines a reply lacks: those that it was `cut` by, and those that the stance's own `bound` left out.

    A larger reply brings the first back as far as they fit beside what it holds then, and counts what remains: so this says
    to call again, and promises nothing. At the largest size `pages` names where they stand, and the first is the one to read.
    """
    most = working_set.MAX_BUDGET_CHARS
    read = f"open {''.join(pages[:1])} with {capabilities.active_spell_call('read_memory', {})[0]}"
    many = cut + bound > 1
    if short:
        # Each word more here took the room of a line.
        said = f"{cut + bound} standing line{'s' * many} missing: "
        if not cut:
            return said + _STANCE_FULL
        again = f"recall {cut if bound else 'again'} with max_chars {most}"
        said += read + " for the first" * (len(pages) > 1) if pages else again
        return f"{said}; for {bound} {_STANCE_FULL}" if bound else f"{said}."
    said = f"{cut + bound} of the person's standing lines {'are' if many else 'is'} not in this reply."
    if cut:
        way = read if pages else f"call {capabilities.active_spell_call('activate_context', {})[0]} again with max_chars {most}"
        way += f" for the first of {cut}" if len(pages) > 1 else f" for {cut} of them" if bound else ""
        said += f" Before you write or decide for {'them' if many else 'it'}, {way} ({subjects})."
    if bound:
        rest = "They have" if many else "It has"
        if cut:
            rest = f"The other {bound} have" if bound > 1 else "The other has"
        said += f" {rest} no room: {_STANCE_FULL}"
    return said


def refs_that_open(vault_root: Path, packet: Mapping[str, Any], purpose: str | None) -> frozenset[str]:
    """The references of the leads that `read_page` opens for this caller as the page of the lead's `read_ref`.

    One look-up covers all leads, through the resolver that the page door asks. A lead that it does not settle keeps
    both references, so a failure here costs characters and never a page.
    """
    from . import memory_refs, request_budget
    from .governance import egress

    leads = {lead["ref"]: lead["read_ref"] for lead in recall_summary._leads(packet)  # noqa: SLF001
             if lead.get("ref") and lead.get("read_ref") and lead["ref"] != lead["read_ref"]}
    if not leads:
        return frozenset()
    try:
        with egress.decide_without_receipt(vault_root):
            found = egress.visible_memory_ref_paths(vault_root, list(leads), purpose=purpose, _optional=True, serve_stale=True) or {}
        return frozenset(ref for ref, path in found.items() if path == leads.get(ref) and memory_refs.read_reference_owner(
            vault_root, vault_root / path) == memory_refs.parse_memory_ref(ref))
    except (Exception, request_budget.ReadBudgetExhausted):  # noqa: BLE001 - see above
        _log.debug("lead references were not looked up", exc_info=True)
        return frozenset()
