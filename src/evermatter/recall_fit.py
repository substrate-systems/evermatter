"""Fit the compact connector reply of a recall to the caller's `max_chars` (OpenSpec fit-recall-replies-to-their-size).

`max_chars` bounds what an engine puts in the packet. The skills list, the saving policy, the rows and the notices have
bounds of their own beside it, so the reply came out longer than its caller asked. The fit runs after the engine, the
release and the projection's own choices, on the released packet alone: it reads the blocks' wire shapes and nothing
that one engine only could tell it.

What rides on every call yields first, then the turn's own skills, and what this turn reached stays longest. Between the
two stand the lines that the person approved for every chat and for this turn's subjects, and that the caller does not
hold: the reply owes them. They outlive every lead but the first two, and a reply that lacks one counts it. The saving
policy shortens and never goes. A reply that already fits is returned as it is.
"""

from __future__ import annotations

import itertools
import json
import logging
import math
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from . import (
    agenda,
    capabilities,
    context_catalogue,
    domain_profiles,
    prominence,
    read_next_action,
    recall_summary,
    stance,
    working_set,
    working_set_state,
)

_log = logging.getLogger(__name__)

#: The reply's field that names each block the fit cut, in part or whole.
OMITTED = "omitted"

#: How far a step cuts its block: to its form without the text on how to use a rule, to the turn's own skills, to the
#: first half of the stance, to a short sentence, to its first lead alone, or away. A number is that of the leads that stay,
#: with the owner's approaches. `_ABOUT` cuts a rules block where no rule is in force. `_USE` cuts every other rules block,
#: and leaves one sentence of the text beside a rule. `_NO_RULE` takes away a block without a rule, and leaves one with a rule.
_ABOUT, _USE, _OWN, _HALF, _BRIEF, _NO_RULE = "about", "use", "own", "half", "brief", "no_rule"
_NAMED, _LEAD, _GONE = "named", "lead", "gone"
_POLICY, _RULES, _LEADS, _STANCE, _PROFILES = "capture_policy", "standing_rules", "task_context", "stance", "domain_profiles"
_LINES = "fitting_lines"
#: The parts of a block that have a place of their own in the order, each named by its block: the profiles that the caller
#: holds, with the block when it owes none; the meanings of the categories; the agenda's rows beyond the day; the count of
#: its agreed follow-ups where it has no row of them; what its rows for the day say beside title, state and id; the
#: sentence that counts the owed lines which the reply lacks; and the key `durable` beside the shortest form of the saving
#: policy, because each longer form holds it. The caller lacks no line without the first two.
_KNOWN, _MEANINGS = f"{_PROFILES}.unchanged", f"{_PROFILES}.category_definitions"
_LATER, _AGREED, _DETAILS, _COUNTED = "agenda.later", f"agenda.{agenda.AGREED_UNDATED}", "agenda.details", "limits.counted"
_DURABLE = f"{_POLICY}.{prominence.CAPTURE_DURABLE_KEY}"
#: The lines of the map that carry a row of a list which the message names: finds, not part of the general map.
_MAP, _FOUND = "map", "map.found"
#: The optional parts in the order they yield, first to go first. A block that this names nowhere goes before all of
#: them. What rides on every call goes before what the turn reached: the owner reads the first again on any call.
_STEPS: tuple[tuple[str, str | int], ...] = (
    (_RULES, _ABOUT),
    ("owner_page", _GONE), ("related", _GONE), ("domain_registers", _GONE),
    ("skills", _OWN), ("map", _GONE),
    # These come once, not on every call: behind the map, which fills any room, none would ever arrive.
    ("learning", _GONE), ("vocabulary_delta", _GONE), ("episode_due", _GONE),
    (_POLICY, _GONE), (_KNOWN, _GONE), ("relevant_due_refs", _GONE),
    # An own skill only shares words or a page with the turn, so it costs nothing that the turn reached.
    ("skills", _GONE), (_RULES, _USE),
    # The count of the follow-ups is worth a later lead, and no row of the agenda, no owed line and no third lead.
    # A line found by likeness may not bear on the turn, so its block goes before the rows that the turn names and the
    # person's own positions.
    (_LINES, 3), ("records", _GONE), ("subject_records", _GONE), (_LINES, _GONE), (_FOUND, _GONE), ("positions", _GONE),
    (_LEADS, 3), (_AGREED, _GONE), (_LATER, _GONE),
    # A profile is of this very subject, and the first lines of the stance are for every chat. So the half of the stance
    # that gives way to the profile comes on the next call, which owes no profile. A line reads without its meaning, and
    # an item for the day without its dates and its plan. Where durable material is found is a hint for the agent.
    (_MEANINGS, _GONE), (_DETAILS, _GONE), (_STANCE, _HALF), (_LEADS, 2), (_PROFILES, _GONE), (_DURABLE, _GONE),
    (_STANCE, _GONE), (_COUNTED, _BRIEF), (_LEADS, 1),
    # That no rule is in force is worth a later lead, and never the only one.
    (_RULES, _NO_RULE), (_LEADS, _GONE),
    (_COUNTED, _GONE), (_RULES, _GONE), ("anchors", _GONE), ("ambiguity", _GONE), ("turn_slice", _GONE),
)
#: The steps that take a find or an owed line: the notices on earlier saves take a shorter form for these.
_WANTED = (*_STEPS[_STEPS.index((_STANCE, _HALF)):], ("records", _LEAD))
#: The parts that answer the turn or change its answer: rows, positions, owed lines, what falls due, the choices and the
#: dates of the day. Beside them stand every lead but the fourth on and a rule block that holds a rule (`_needed`).
_NEEDED = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "records", "subject_records", _LINES, "positions", "relevant_due_refs", "anchors", "ambiguity", "turn_slice",
    _STANCE, _PROFILES, _DETAILS, _COUNTED, _FOUND,
})


def _needed(part: str, how: str | int) -> bool:
    """Whether the step takes something that the turn needs: where the caller named no size, the reply grows for it."""
    if part == _LEADS:
        return how != 3
    if part == _RULES:
        return how == _GONE
    return part in _NEEDED


#: The sentence that counts the missing lines: its long form, above its short one and none.
_LONG = 2
#: The blocks that hold what this turn reached.
_REACHED = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "records", "subject_records", _LINES, "positions", "task_context", "standing_rules", "anchors", "ambiguity",
    "turn_slice",
})
#: The owner's approaches for the task, all as one item of `task_context`.
_APPROACHES = ("methods", 0)
#: The steps that take the second lead and the first.
_FIRST_LEADS = ((_LEADS, 1), (_LEADS, _GONE))
#: The blocks of rows, which a page search never finds.
_ROWS = ("records", "subject_records")
#: How many collections, and how many rows of each, make the short form of the rows that a reached collection keeps.
_FEW = 2
#: The fields that no step cuts: they carry identity, permissions, recovery and exact status. `later_turns` comes with
#: the first reply of a conversation alone, and the token of that reply tells the engine not to send it again.
_STATUS = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "user_summary", "limits", "next_action", "intent_resolution", "abstained", "abstention", "agenda",
    "capture_scopes", "pending_write_refs", "unsettled_writes", "served_context_id", "continuity", "notice",
    "later_turns",
})
#: The lists that a block shortens from the end before it goes: the projection's own, and the rows' whole entries.
_LISTS: Mapping[str, tuple[str, ...]] = {
    **{name: lists for name, lists in recall_summary._BLOCK_ITEM_LISTS.items() if name != "skills"},  # noqa: SLF001
    "records": ("entries",), "subject_records": ("entries",),
}

#: The forms of the status, each shorter than the one before and holding its changes too: whole, the agenda without the
#: dated rows that carry no mark, then without its agreed follow-ups too, then as its counts, and one short sentence each
#: for summary, limits and next step. A shorter one serves only when it lets the reply hold more of what `_Cutting._held`
#: counts. The two forms with marked rows exist only for an agenda that marks some: nothing else warns of what ends.
_WHOLE, _MARKED, _RAISED, _COUNTS, _SHORT = _FORMS = range(5)
#: What the agenda keeps as counts.
_AGENDA_COUNTS = ("available", "reason", "day", "counts", "cut", "unchecked")  # nosemgrep: ep-word-set -- closed fields of the agenda block.
#: Its rows for the day, and what each keeps in its short form.
_DAY_ROWS, _DAY_ROW = ("today", "overdue"), ("title", "state", "id")  # nosemgrep: ep-word-set -- closed fields of the agenda block.
#: What it keeps for the day: all but the rows that wait, that come in the next days, that ended, and that were agreed.
_AGENDA_DAY = (*_AGENDA_COUNTS, "plans", "closed_left_out", "raise_rule", *_DAY_ROWS)  # nosemgrep: ep-word-set -- closed fields of the agenda block.

_SAYS_CUT = "This reply was cut to fit."
_LIMIT_CUT = "This reply was cut to fit max_chars. What `omitted` names may still be in memory: "
_LIMIT_CUT_GROW = "ask again with a larger max_chars, or use search_memory."
_LIMIT_CUT_FULL = "use search_memory for it."
_LIMIT_ROWS = "Records rows were left out, and search_memory finds no rows: check query_records before saying what the person has, bought or planned."
#: What a recall that was incomplete says of its rows: where `_LIMIT_ROWS` says more, these go.
_INCOMPLETE_ROWS = tuple(
    sentence.partition("<names>")[0]
    for sentence in (recall_summary._LIMIT_INCOMPLETE_RECORDS, recall_summary._LIMIT_INCOMPLETE_RECORDS_WORDS,  # noqa: SLF001
                     recall_summary._LIMIT_INCOMPLETE_BEYOND_RECORDS)  # noqa: SLF001
)
#: What every form of the status says when a rule that the packet held was cut, or when the block's own text no longer says
#: that rules may exist beyond it. A cut block that was checked and is empty has the same name in `omitted`.
_LIMIT_RULES = "Rules in force may exist that this reply does not show: look with response_detail='full' or read_page."
#: How to use a rule, where the block's own text takes the room of the rules.
_RULES_USE = "Rules in force on the pages this turn reached: apply only one that settles the question, and name its title and date."
_RULES_UNCHECKED = " Say that a later change to a rule may not be shown."
_LIMIT_AGENDA_COUNTS = "The agenda shows only counts for <names>."
_LIMIT_AGENDA_DAY = "The agenda shows only items of <names> for today or overdue, and counts for the rest."
#: The same where these are in their short form, and what is said of that form beside other rows. The first is short: a
#: longer one took the room of an owed line.
_LIMIT_AGENDA_TITLES = "The agenda shows only item titles of <names> for today or overdue, and counts for the rest."
_LIMIT_AGENDA_NO_DATES = " Items for today or overdue stand without dates and plan."
#: The same where some of the later rows came back.
_LIMIT_AGENDA_SOME = "The agenda shows only some items of <names>, and counts for the rest."
#: What both leave out where all agreed follow-ups left with their count. No sentence names them without their rule: an
#: agent took a count alone as leave to mention the items in a crisis.
_AGENDA_REST = ", and counts for the rest"
_LIMIT_AGENDA_MARKED = "The agenda shows only the most urgent items of <names>, and counts for the rest."
_LIMIT_AGENDA_UNMARKED_NO_DATES = " Unmarked items for today or overdue stand without dates and plan."
_SHORT_LEADS = "Memory found <n>."
_SHORT_LIMIT = "More may still be in memory."
#: The same after a recall that was incomplete, where the fit itself cut no rows.
_SHORT_LIMIT_ROWS = "More may still be in memory: check query_records before saying what the person has, bought or planned."
_SHORT_RESET = "Discard the skills and approaches you hold. "
_RESET, _AMBIGUOUS, _METHOD, _SKILLS = "method_reset", "ambiguous", "method_selected", "skill_check"
#: What the move to the catalogue says in place of `SKILLS_LISTED` when the reply holds a part of it.
_SKILLS_SOME = "Only some of the owner's skills and collections are listed; the skills note finds the rest."
#: How the engine's summary of an ambiguous message ends, although the choices stand in a block of their own.
_CHOICES, _CHOICES_HERE = ", and next_action lists the choices", ", and this reply lists the choices"
_CHOICES_SOME = ", and this reply lists some of the choices"
#: How the engine's summary tells the agent to use the leads that it counts.
_OPEN = (" Open it with read_page before relying on it.", " Open one with read_page before relying on it.")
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
    the reply holds in part or not at all. `lacks` compares the replies of one packet: the less is the better one, and
    nothing is one that lacks no find and no owed line. `shortened` says that the reply is not the released one, also
    where only its words are shorter or only names of lists left it, which `cut` does not tell.
    """

    packet: dict[str, Any]
    reply: dict[str, Any]
    cut: tuple[str, ...] = ()
    lacks: tuple[int, ...] = ()
    shortened: bool = False


def text_chars(reply: Any, most: float = math.inf) -> int:
    """Characters of the JSON text that the connector sends for `reply`: keys and escapes included.

    The tool writes it, and the transport writes it again when it adds a line (`authorization_transport`). The two spell
    some numbers differently, so the longer text counts. Above `most` the first text alone settles it.
    """
    from fastmcp.tools.base import default_serializer

    rewritten = len(json.dumps(reply, ensure_ascii=False, separators=(",", ":"), default=str))
    return rewritten if rewritten > most else max(len(default_serializer(reply)), rewritten)


def lines_chars(reply: Mapping[str, Any]) -> int:
    """Characters that the fitting lines take in `reply`.

    Where the caller named no size, the room that is held back for general parts rises by them, so that the block pushes
    no other part out.
    """
    # The braces are not the block's, and the comma that joins it to the reply is.
    return text_chars({_LINES: reply[_LINES]}) - 1 if _LINES in reply else 0


def added_chars(add: Callable[[dict[str, Any]], Any]) -> int:
    """Characters that `add` puts on a recall reply after the fit."""
    # A fitted summary ends with the vault in brackets, so a line that is added to it brings its own full stop.
    probe = {"user_summary": "(a)"}
    return text_chars(add(probe)) - text_chars(probe)


def fit(
    packet: dict[str, Any], appended: Mapping[str, Any], limit: int, *,
    turn: str = "", own_chars: int = 0, stance_half: int = 0, opens: Callable[[], Collection[str]] = frozenset,
    grows: bool = True, policy_in_full: bool = True, carry: int | None = None,
) -> Fitted | None:
    """The compact reply of the released `packet` with the seam's `appended` fields, within `limit` characters.

    `own_chars` bounds the skills that the fit itself finds for the `turn`, and `stance_half` the first half of the
    stance. `opens` finds the leads whose `ref` opens their page, and a reply that fits never asks. `grows` says whether
    the caller could ask for more characters, and `policy_in_full` whether this call in full detail returns the saving
    policy. None means that the reply needs more room: its status alone does not fit, or it would hold nothing that the
    turn reached although something was found. `carry` is given where the caller named no size: `limit` then bounds only
    what the turn can do without, beside what the fitting lines take (`lines_chars`), and the reply grows for what it
    needs, up to `carry` characters.
    """
    if grows and _found_no_room(packet):
        return None
    # The short words lose nothing, so they come before any step, and a reply that they make fit was not cut.
    for form in (packet, _worded(packet)):
        reply = recall_summary.project(form) | dict(appended)
        if text_chars(reply) <= _most(limit, carry, reply):
            return Fitted(packet, reply, shortened=form is not packet)
    # The names of lists are the first to go, before a limit, a row or a lead. They return where the room is left.
    bare = recall_summary.without_lists(packet)
    work = _Cutting(bare, reply, dict(appended), limit, turn=turn, own_chars=own_chars, stance_half=stance_half,
                    opens=opens(), grows=grows, policy_in_full=policy_in_full, carry=carry)
    best: Fitted | None = None
    held, kept = (0 if work.reached else -1, False, False), {}
    for form in _FORMS:
        if form in (_MARKED, _RAISED) and not work.marks:
            continue
        # The sentence that counts the missing lines goes before the agenda gives up rows: it is none of what `_held`
        # counts, and every line is gone before it can cost any of that. A form without rows keeps it: the shortest
        # status, which never says it, holds more than such a form without it.
        for counted in (True, False) if form < _COUNTS else (True,):
            found = work.fitted(form, counted=counted)
            if found is not None and found[1] > held:
                best, held, kept, shape = *found, form
            if held == work.wants:
                break
        if held == work.wants:
            break
    if best is not None and work.marks and shape >= _COUNTS:
        # A row to raise outlives the owed lines. A form without rows won, so a form with them takes its place where it
        # holds as much once the owed lines have given way.
        for form in (_WHOLE, _MARKED, _RAISED):
            found = work.fitted(form, counted=False, yielding=held)
            if found is not None and found[1] >= held:
                best, held, kept = found
                break
    if best is not None:
        best, held, kept = work.day_in_short(kept) or (best, held, kept)
        best = work.for_the_selected(best, held, kept)
    if best is not None and bare is not packet:
        for sentence in (recall_summary._LIMIT_WORDS_UNSHOWN, recall_summary._SUMMARY_WORDS_UNSHOWN):  # noqa: SLF001
            named = recall_summary.reworded(best.reply, sentence, bare, packet)
            if text_chars(named) <= max(_most(limit, carry, named), text_chars(best.reply)):
                best = best._replace(reply=named)
    return best


def _most(limit: float, carry: int | None, reply: Mapping[str, Any]) -> float:
    """How long a reply may be with parts that the turn can do without."""
    return limit if carry is None else min(limit + lines_chars(reply), carry)


class _Cutting:
    """One reply being cut. Each optional part has a level: its fullest form, fewer items below it, and 0 for none."""

    def __init__(
        self, packet: dict[str, Any], uncut: Mapping[str, Any], appended: dict[str, Any], limit: int, *,
        turn: str, own_chars: int, stance_half: int, opens: Collection[str], grows: bool, policy_in_full: bool,
        carry: int | None = None,
    ) -> None:
        self.packet, self.appended, self.limit, self.opens, self.grows = packet, appended, limit, opens, grows
        self.carry = carry
        self.own = _own_skills(packet, turn, own_chars) if "skills" in uncut else []
        # Only blocks that the reply carries: one that the projection already left out is not a cut.
        self.named = [name for name in uncut if name in packet and name not in _STATUS]
        #: The forms of each block that shortens by form, the shortest first: the policy's shortest is status.
        rest = _POLICY_REST if policy_in_full else ""
        self.forms = {name: forms for name in self.named if (forms := _forms(name, packet[name], rest))}
        self.rules = len(_items(packet[_RULES], _RULES)) if _RULES in self.named else 0
        self.stance: list[dict[str, Any]] = packet[_STANCE].get("items") or [] if _STANCE in self.named else []
        self.half = _first_half(self.stance, stance_half)
        self.profiles: list[dict[str, Any]] = packet[_PROFILES].get("profiles") or [] if _PROFILES in self.named else []
        #: The profiles whose lines the caller does not hold, each by its place.
        self.owed = [place for place, entry in enumerate(self.profiles)
                     if entry.get("lines") and entry.get("state") != recall_summary._UNCHANGED]  # noqa: SLF001
        #: The domains of the owed profiles that the message itself selected.
        self.picked = {self.profiles[place]["domain"] for place in self.owed if _selected(self.profiles[place])}
        #: The places in the map of the lines that carry a row of a list.
        self.found = _found_in_map(packet.get(_MAP)) if _MAP in self.named else []
        parts = (*self.named, _KNOWN, _MEANINGS, _LATER, _AGREED, _DETAILS, _COUNTED, _DURABLE, _FOUND)
        self.full = {part: level for part in parts if (level := self._fullest(part))}
        ordered = {part for part, _ in _STEPS}
        self.steps: list[tuple[str, str | int]] = [(name, _GONE) for name in self.named if name not in ordered] + [
            step for step in _STEPS if step[0] in self.full]
        #: Whether the rows show one that the message names by its title.
        named = self.named_rows = "records" in self.forms and bool(_found_by_name(packet["records"]))
        #: The highest level of the rows that holds only a few of them; 0 where the packet has no such form.
        self.few = 0 if named or "records" not in self.forms else _row_forms(packet["records"])[1]
        if self.few:
            # The first rows of a reached collection are what the turn asked about. The other rows go where the whole
            # block went, and these stay until the general lists, the agenda's unmarked rows, the agreed follow-ups, the
            # later leads and the second lead have gone.
            self.steps[self.steps.index(("records", _GONE))] = ("records", self.few)
            kept = [("records", 1), ("records", _GONE)]
            # Sums are found rows too, and a heading of the rows can point at them: they stay as long as the first row.
            if ("subject_records", _GONE) in self.steps:
                self.steps.remove(("subject_records", _GONE))
                kept.insert(1, ("subject_records", _GONE))
            place = self.steps.index((_LEADS, 2)) + 1 if (_LEADS, 2) in self.steps else len(self.steps)
            self.steps[place:place] = kept
        if self.found:
            # A row on a list's line is the same find as the first rows of a reached collection, and stays as long.
            self.steps.remove((_FOUND, _GONE))
            place = self.steps.index((_LEADS, 2)) + 1 if (_LEADS, 2) in self.steps else len(self.steps)
            self.steps.insert(place, (_FOUND, _GONE))
        if named:
            # A row that the message names by its title is worth every owed line and every lead but the first, and
            # its call goes last of all.
            self.steps[self.steps.index(("records", _GONE))] = ("records", _NAMED)
            first = (_LEADS, _GONE)
            place = self.steps.index(first) if first in self.steps else len(self.steps)
            self.steps.insert(place, ("records", _LEAD))
        self.reached = [name for name in self.named if name in _REACHED and _items(packet[name], name)]
        self.marks = _marks(packet.get("agenda"))
        self.leads = _LEADS in self.reached and _items(packet[_LEADS], _LEADS)[0] != _APPROACHES
        #: The steps of the shortest status, where the first lead yields last: no shorter form is left to make it room.
        gone = (_LEADS, _GONE)
        self.last = [(_LEADS, _LEAD) if step == gone else step for step in self.steps] + [gone] if self.leads else self.steps
        if named:
            self.steps = [*self.steps, ("records", _GONE)]
            self.last = [*self.last, ("records", _GONE)]
        #: Whether a row was found by its name: a form of the rows above their first, which is the call that reads them,
        #: shows it.
        self.by_name = named and bool(_found_by_name(packet["records"])[0].get("rows"))
        self.wants = self._held(self.full)

    def _fullest(self, part: str) -> int:
        """The level of a part as released; 0 for a part that this packet does not have."""
        block = self.packet.get(part.partition(".")[0])
        if part in self.forms:
            return len(self.forms[part])
        if part == "skills":
            return max(len(self.own), 1) + 1
        if part == _PROFILES:
            return len(self.owed)
        if part == _FOUND:
            return len(self.found)
        if part == _MAP and self.found:
            return len(block["items"]) - len(self.found)
        if part == _KNOWN:
            return int(_PROFILES in self.named and (not self.owed or len(self.owed) < len(self.profiles)))
        if part == _MEANINGS:
            return int(bool(self.owed and block.get("category_definitions")))
        if part == _LATER:
            return len(_later_rows(block))
        if part == _AGREED:
            return int(bool(_follow_ups_counted(block)))
        if part == _DETAILS:
            return int(_day_in_short(block) != block)
        if part == _COUNTED:
            return _LONG if self.owed or _STANCE in self.named else 0
        if part == _DURABLE:
            return int(_POLICY in self.named and prominence.CAPTURE_DURABLE_KEY in block)
        items = max(len(_items(block, part)), 1)
        # A rules block has one level above its rules: beside its whole text, not only the sentence that replaces it.
        return items + (part == _RULES and len(str(block.get("about") or "")) > len(_RULES_USE))

    def _complete(self, part: str) -> int:
        """The level from which a part lacks nothing that the caller lacks: a rules block may still lack the text that
        explains it, and a profiles block the meanings of its categories and the profiles that the caller holds."""
        if part == _RULES:
            return self.rules or 1
        if part == _KNOWN:
            return int(not self.owed and bool(self.packet[_PROFILES].get("omitted")))
        return self.full[part] if "." not in part else 0

    def _hides_rules(self, levels: Mapping[str, int]) -> bool:
        """Whether rules may exist that the reply neither shows nor speaks of in the block's own text."""
        level = levels.get(_RULES)
        if level is None or level == self.full[_RULES]:
            return False
        block = self.packet[_RULES]
        partial = block.get("state") not in ("ready", "empty") or block.get("overflow_refs") or block.get("omitted")
        return level < self.rules or bool(partial)

    def _held(self, levels: Mapping[str, int]) -> tuple[int, bool, bool]:
        """How much a reply holds of what it should, the most wanted first, to compare the forms of the status by.

        That is how many of four it holds: something that the turn reached, the first lead, a rule in force, a row found
        by its name. Then the lead before the others, and the row before the rule. A standing line is none of them: it
        answers no question.
        """
        reached = [name for name in self.reached if levels[name]]
        # The first lead is the block's first item, so any level holds it.
        lead = self.leads and _LEADS in reached
        # The call that reads the row is not the row: the turn named it, so the longer words of the status do not take its room.
        named = self.by_name and levels["records"] > 1
        # The same holds for the first rows of a collection that the words reached: a form of the status that keeps them
        # holds more than one that gives them up for its agenda. A list's line with a row of it is the same find.
        few = (bool(self.few) and levels["records"] > 0) or levels.get(_FOUND, 0) > 0
        return bool(reached) + lead + (_RULES in reached) + named + few, lead, named

    def _floor(self, part: str, how: str | int) -> int:
        """The level to which a step cuts its part."""
        if isinstance(how, int):
            return how + (_APPROACHES in _items(self.packet[part], part))
        if how == _NO_RULE:
            return self.full[part] if self.rules else 0
        if how == _ABOUT:
            return 1 if self.packet[part].get("state") == "empty" else self.full[part]
        if how == _USE:
            return self._complete(part)
        if how == _HALF:
            return self.half
        if how == _NAMED:
            return 1 + len(_found_by_name(self.packet[part]))
        if how == _OWN:
            return max(len(self.own), 1)
        return int(part == _POLICY or how in (_LEAD, _BRIEF))

    def day_in_short(self, kept: Mapping[str, int]) -> tuple[Fitted, tuple[int, bool, bool], dict[str, int]] | None:
        """What `fitted` gives with only title, state and id of the items for the day, where an owed line is missing at the
        levels in `kept` and that reply holds more in the order of the steps. None where the items keep their dates.

        They go for owed lines, so a second lead that fits without them never takes the room of these lines."""
        owed = [part for part, lines in ((_STANCE, self.stance), (_PROFILES, self.owed)) if lines]
        if _DETAILS not in self.full or all(kept[part] == self.full[part] for part in owed):
            return None
        found = self.fitted(_WHOLE, short=True)
        if found is None:
            return None
        _, held, levels = found
        more = self._after_dates(levels) > self._after_dates(kept) and self._owed_first(levels) >= self._owed_first(kept)
        return found if held >= self._held(kept) and more else None

    def for_the_selected(self, best: Fitted, held: tuple[int, bool, bool], kept: Mapping[str, int]) -> Fitted:
        """`best`, or the fullest form of the agenda that holds the lines of each profile that the message itself selected.

        The dates of the day's rows give way to such a profile first, then the rows, which the agenda still counts.
        Nothing found does: the reply holds no less than `held`, nor than the finds at the levels in `kept`. A row to
        raise does not either: no standing line takes its place."""
        def holds(reply: Fitted) -> bool:
            return self.picked <= {entry["domain"] for entry in (reply.packet.get(_PROFILES) or {}).get("profiles", ())
                                   if entry.get("lines")}

        if holds(best):
            return best
        raised = _rows_to_raise(best.packet.get("agenda"))
        for form in _FORMS:
            if form in (_MARKED, _RAISED) and not self.marks:
                continue
            found = self.fitted(form, short=True)
            if (found is not None and found[1] >= held and holds(found[0]) and self._finds(found[2]) >= self._finds(kept)
                    and _rows_to_raise(found[0].packet.get("agenda")) >= raised):
                return found[0]
        return best

    def _owed_first(self, levels: Mapping[str, int]) -> tuple[int, int]:
        """The owed lines that outlive the third lead: the first half of the stance, then the profile entries."""
        return min(levels.get(_STANCE, 0), self.half), levels.get(_PROFILES, 0)

    def _finds(self, levels: Mapping[str, int]) -> list[int]:
        """What a reply holds of the rows that the turn found and of the first two leads, to compare two replies by. The
        third lead and the positions are none of it: a whole profile outlives them on a day without an agenda too."""
        return self._by_step(levels, self.steps, lambda place, step: step[0] in (*_ROWS, _FOUND) or step in _FIRST_LEADS)

    def _after_dates(self, levels: Mapping[str, int]) -> list[int]:
        """What a reply holds of all that goes after the dates of the day, to compare two replies by."""
        first = self.steps.index((_DETAILS, _GONE)) + 1
        return self._by_step(levels, self.steps, lambda place, _step: place >= first)

    def _by_step(
        self, levels: Mapping[str, int], steps: list[tuple[str, str | int]], counts: Callable[[int, tuple[str, str | int]], bool],
    ) -> list[int]:
        """How much a reply holds of the part that each step takes, the last step first. Only a step that `counts`, asked
        with its place and the step, is in it. The sentence on missing lines is none of it, nor is the key `durable`:
        neither the dates nor a notice goes for it."""
        there, amounts = dict(self.full), []
        for place, (part, how) in enumerate(steps):
            if part not in (_COUNTED, _DURABLE) and counts(place, (part, how)):
                amounts.append(min(levels[part], there[part]))
            there[part] = min(there[part], self._floor(part, how))
        return amounts[::-1]

    def _lacks(self, levels: Mapping[str, int], packet: Mapping[str, Any]) -> tuple[int, ...]:
        """What a reply lacks, by the steps of the shortest status, where the first lead goes last: so what the cut keeps
        longest decides first. Then the blocks that the turn reached, and their items and rows."""
        first = next((at for at, step in enumerate(self.last) if step in _WANTED), len(self.last))
        whole, held = (
            (*self._by_step(at, self.last, lambda place, _step: place >= first), *_reached_counts(of))
            for at, of in ((self.full, self.packet), (levels, packet)))
        lacks = tuple(there - here for there, here in zip(whole, held, strict=True))
        return lacks if any(lacks) else ()

    def fitted(
        self, form: int, short: bool = False, *, counted: bool = True, yielding: tuple[int, bool, bool] | None = None,
    ) -> tuple[Fitted, tuple[int, bool, bool], dict[str, int]] | None:
        """The fullest reply with this form of the status, how much of what is wanted it holds, and its levels. Only a
        `short` one may give up the dates of the items for the day, and one not `counted` has no sentence on missing
        lines. The owed lines give their room to what the turn reached in the shortest status, when it holds none of
        that, and in a form that is `yielding`, up to what another form holds."""
        levels, taken = dict(self.full), []
        if not counted and _COUNTED in levels:
            levels[_COUNTED] = 0
        steps = iter(step for step in (self.last if form == _SHORT else self.steps) if short or step[0] != _DETAILS)
        # One step at a time: the sentence on a missing line can be longer than the line, so a step may add characters.
        while not self._fits(levels, form, needed=False):
            # A step that takes something needed waits until the reply is longer than `carry`.
            spared = self.carry is not None and self._fits(levels, form, needed=True)
            step = next(((part, how) for part, how in steps
                         if self._floor(part, how) < levels[part] and not (spared and _needed(part, how))), None)
            if step is None:
                if self._fits(levels, form, needed=True):
                    break
                return None
            part, how = step
            if how != _BRIEF:  # the long form of the sentence does not come back: its room goes to the lines it is about
                taken.append((part, levels[part]))
            levels[part] = self._floor(part, how)
        # Put back what still fits, the most wanted first: a block's items from the front, and whole blocks where a
        # large one left room. The last step is the block that this shortens.
        back = list(reversed(taken))
        # The turn may ask for the day itself, so what its items say of their dates comes back before anything else.
        back.sort(key=lambda step: step[0] != _DETAILS)
        # A block of rows that is shorter than its call and the sentence on rows left out makes room as it comes back:
        # so it comes first, before what needs that room.
        back.sort(key=lambda step: not self._frees(levels, step, form))
        full = self._put_back(levels, back, form)
        wanted = yielding or ((1, False, False) if form == _SHORT else None)
        if wanted and self.reached and self._held(full) < wanted:
            # An owed line is no find, and neither is the key `durable`. So they do not take the room of the only one, and
            # give it up when no step has taken them yet.
            stance, profiles = levels.get(_STANCE, 0), levels.get(_PROFILES, 0)
            standing = [(part, to) for part, to in (
                (_STANCE, min(stance, self.half)), (_DURABLE, levels.get(_DURABLE, 0)), (_PROFILES, profiles),
                (_STANCE, stance)) if to]
            for base, more in ((levels, []), (levels | {part: 0 for part, _ in standing}, standing)):
                found = self._put_back(base, sorted([*more, *back], key=lambda step: step[0] not in self.reached), form)
                if self._held(found) >= wanted and self._fits(found, form, needed=True):
                    full = found
                    break
        reply = self._compose(full, form)
        return reply._replace(lacks=self._lacks(full, reply.packet)), self._held(full), full

    def _frees(self, levels: Mapping[str, int], step: tuple[str, int], form: int) -> bool:
        """Whether the reply gets no longer when the block of rows that a step took comes back."""
        return step[0] in _ROWS and self._chars({**levels, step[0]: step[1]}, form) <= self._chars(levels, form)

    def _put_back(self, levels: Mapping[str, int], back: list[tuple[str, int]], form: int) -> dict[str, int]:
        full = dict(levels)
        for part, level in back:
            full[part] = self._raised(full, part, level, form)
        return full

    def _raised(self, levels: Mapping[str, int], part: str, to: int, form: int) -> int:
        """The most of `part` that fits beside `levels`, up to `to`: it stops at the first item that does not fit."""
        def fits(level: int) -> bool:
            # Only a needed part may take the room above `limit`, so nothing else comes back into a reply that grew.
            return self._fits({**levels, part: level}, form, needed=_needed(part, level))

        level = levels[part]
        if level < to and fits(to):
            return to
        while level + 1 < to and fits(level + 1):
            level += 1
        return level

    def _chars(self, levels: Mapping[str, int], form: int) -> int:
        return text_chars(self._compose(levels, form).reply, self.limit)

    def _fits(self, levels: Mapping[str, int], form: int, *, needed: bool) -> bool:
        """Whether the reply of these levels is within `limit`, or for a `needed` part within `carry`."""
        reply = self._compose(levels, form).reply
        most = self.carry if needed and self.carry is not None else _most(self.limit, self.carry, reply)
        return text_chars(reply, most) <= most

    def _compose(self, levels: Mapping[str, int], form: int) -> Fitted:
        # The text that a rules block explains itself with is not something left out; a rule or the block itself is.
        cut = [part.partition(".")[0] for part in dict.fromkeys(part for part, _ in self.steps) if levels[part] < self._complete(part)]
        trimmed: dict[str, Any] = {}
        for name, value in self.packet.items():
            kept = self._kept(name, value, levels, form)
            if kept is not None or value is None:
                trimmed[name] = kept
        if trimmed.get("agenda") is not self.packet.get("agenda"):
            cut.append("agenda")
        appended = {key: value for key, value in self.appended.items() if not (key == "update_notice" and form == _SHORT)}
        missing = self._missing(levels, form) if cut else []
        if cut:
            # The token goes on saying that the caller holds the profiles it holds.
            _unattest(trimmed, [name for name in cut if name != _PROFILES or self.owed])
        # The policy is no part of memory: `omitted` names it, and the token leaves the rest of it owed.
        if form == _SHORT or set(cut) - {_POLICY}:
            self._say(trimmed, cut, missing, form)
        elif missing:
            trimmed["limits"] = [*missing, *(trimmed.get("limits") or ())]
        if self._hides_rules(levels):
            trimmed["limits"] = [*(trimmed.get("limits") or ()), _LIMIT_RULES]
        named = {OMITTED: cut} if cut else {}
        # The short words stand in the reply alone: the delivery records read each line's own reference, and each lead's path.
        return Fitted(trimmed, recall_summary.project(_worded(trimmed, self.opens)) | named | appended, tuple(cut),
                      shortened=True)

    def _kept(self, name: str, block: Any, levels: Mapping[str, int], form: int) -> Any:
        """What is left of a field of the packet at these `levels`; None for a block that is gone."""
        if name == "agenda":
            counted = _follow_ups_counted(block) if levels.get(_AGREED) else None
            if form >= _COUNTS:
                return _agenda_less(block, _AGENDA_COUNTS, counted=counted)
            less = _agenda_less(block, _AGENDA_DAY, _later_rows(block)[:levels.get(_LATER, 0)], counted, marked=True)
            less = less if levels.get(_DETAILS, 1) else _day_in_short(less)
            return less if form == _WHOLE else _agenda_in(less, form)
        if name == _PROFILES and name in self.named:
            return self._profiles(block, levels)
        if name == _MAP and self.found:
            return self._map(block, levels)
        if name not in self.full or levels[name] == self.full[name]:
            return block
        if name == _POLICY and levels[name] == 1 and levels.get(_DURABLE):
            key = prominence.CAPTURE_DURABLE_KEY
            return {**self._at(name, block, 1), key: block[key]}
        return self._at(name, block, levels[name]) if levels[name] else None

    def _map(self, block: Mapping[str, Any], levels: Mapping[str, int]) -> Mapping[str, Any] | None:
        """The map with its first general lines and its first lines that carry a row, each in its own place."""
        general, found = levels.get(_MAP, 0), levels.get(_FOUND, 0)
        others = [place for place in range(len(block["items"])) if place not in self.found]
        places = {*others[:general], *self.found[:found]}
        if len(places) == len(block["items"]):
            return block
        return {**block, "items": [block["items"][place] for place in sorted(places)]} if places else None

    def _profiles(self, block: Mapping[str, Any], levels: Mapping[str, int]) -> dict[str, Any] | None:
        """The profiles block with its first owed entries, and each entry that it had to give up named in `omitted`."""
        count, known = levels.get(_PROFILES, 0), levels.get(_KNOWN, 1)
        held, lost = self.owed[:count], [self.profiles[place] for place in self.owed[count:]]
        if not held and (lost or not known):
            return None
        short = {**block, "profiles": [
            entry for place, entry in enumerate(self.profiles) if place in held or (known and place not in self.owed)]}
        if lost:
            short["omitted"] = [*(block.get("omitted") or ()), *(
                {"domain": entry["domain"], "label": entry["label"], "ref": _page(entry["lines"][0]), "basis": entry.get("basis")}
                for entry in lost)]
        used = {category for place in held for line in self.profiles[place]["lines"] for category in line.get("categories") or ()}
        meanings = block.get("category_definitions") or []
        shown = [item for item in meanings if levels.get(_MEANINGS, 1) and (not lost or item["category"] in used)]
        if len(shown) < len(meanings):
            short["definitions_omitted"] = int(block.get("definitions_omitted") or 0) + len(meanings) - len(shown)
            short["category_definitions"] = shown
            if not shown:
                del short["category_definitions"]
        return short

    def _missing(self, levels: Mapping[str, int], form: int) -> list[str]:
        """The sentence that counts the standing lines which the reply lacks; nothing where it lacks none or has no room."""
        level = min(levels.get(_COUNTED, 0), 0 if form == _SHORT else 1 if form == _COUNTS else _LONG)
        lines = self.stance[levels.get(_STANCE, 0):]
        entries = [self.profiles[place] for place in self.owed[levels.get(_PROFILES, 0):]]
        gone = [*lines, *(line for entry in entries for line in entry["lines"])]
        bound = int(self.packet[_STANCE].get("omitted") or 0) if _STANCE in self.named else 0
        if not level or not (gone or bound):
            return []
        subjects = ", ".join([*(str(entry["label"]) for entry in entries), *([_EVERY_CHAT] if lines else [])])
        pages = [] if self.grows else list(dict.fromkeys(_page(line) for line in gone))
        return [_lines_missing(len(gone), bound, subjects, pages, short=level < _LONG)]

    def _at(self, name: str, block: Any, level: int) -> Any:
        """`block` in its form of this `level`, or with its first `level` items."""
        if name in self.forms:
            return self.forms[name][level - 1]
        if name == "skills":
            return _own_block(block, self.own[:level])
        items = _items(block, name)
        kept = items[:level]
        if isinstance(block, list):
            return [block[index] for _, index in kept]
        short = {key: value for key, value in block.items() if key != "generation"}
        for key in _LISTS.get(name, ()):
            if isinstance(block.get(key), list):
                short[key] = [block[key][index] for held, index in kept if held == key]
        if _APPROACHES in items[level:]:
            del short["methods"]
        if name == _RULES and level < self.full[name] and self.full[name] > len(items):
            short["about"] = _RULES_USE + (_RULES_UNCHECKED if block.get("supersession") == "unchecked" else "")
        if type(block.get("omitted")) is int or name == _STANCE:
            # The block's own count of what it lacks.
            short["omitted"] = int(block.get("omitted") or 0) + sum(item != _APPROACHES for item in items[level:])
        return short

    def _say(self, trimmed: dict[str, Any], cut: list[str], missing: list[str], form: int) -> None:
        """Say in the summary, the limits and the next step that the reply was cut, and nothing that is no longer so."""
        from . import serving_vault

        suffix = serving_vault.summary_suffix(mark_read_only=True)
        rows = [_LIMIT_ROWS] if any(name in cut for name in _ROWS) else []
        summary = str(trimmed.get("user_summary") or "").removesuffix(suffix).strip()
        if line := recall_summary._agenda_line(self.packet):  # noqa: SLF001 - the summary counts the agenda that stays
            summary = summary.replace(line, recall_summary._agenda_line(trimmed))  # noqa: SLF001
        if form == _SHORT and (leads := len(recall_summary._leads(self.packet))):  # noqa: SLF001
            # The leads carry their titles. That nothing matched, or was searched, the reply shows nowhere else.
            summary = _SHORT_LEADS.replace("<n>", f"{leads} lead{'s' * (leads > 1)}")
        if not any(item.get("collection_profile") != "planning" for item in recall_summary._leads(trimmed)):  # noqa: SLF001
            for sentence in _OPEN:  # the reply names no page to open
                summary = summary.replace(sentence, "")
        summary = summary.replace(_CHOICES, self._choices(trimmed))
        summary = f"{summary} {_SAYS_CUT}".strip()
        if form == _SHORT:
            # What sends the agent to the rows stays, whoever cut them, and that the leads can be older than the vault.
            older = [sentence for sentence in trimmed.get("limits") or () if sentence == recall_summary._LIMIT_STALE]  # noqa: SLF001
            asked = [sentence for sentence in trimmed.get("limits") or () if "query_records" in sentence]
            named = [sentence for sentence in asked if not sentence.startswith(_INCOMPLETE_ROWS)]
            limits = [_SHORT_LIMIT if rows or named == asked else _SHORT_LIMIT_ROWS, *older, *rows, *named]
        else:
            limits = [_LIMIT_CUT + (_LIMIT_CUT_GROW if self.grows else _LIMIT_CUT_FULL), *missing, *rows]
            # The first sentence says that not all fitted, and the second covers the rows of an incomplete recall.
            said = (recall_summary._LIMIT_DID_NOT_FIT, *(_INCOMPLETE_ROWS if rows else ()))  # noqa: SLF001
            shows = _agenda_shows(self.packet["agenda"], trimmed["agenda"], form) if "agenda" in cut else ""
            limits += [_agenda_said(sentence, shows) if shows else sentence
                       for sentence in trimmed.get("limits") or () if not sentence.startswith(said)]
        trimmed["user_summary"] = f"{summary} {suffix}"
        trimmed["limits"] = limits
        if entry := self._unread(trimmed):
            args = {"action": "find_title", "title": entry["matched"]["title"], "collection": entry["collection"]["ref"]}
            from .records_digest import Cut

            move = read_next_action.move(self.packet, records=[Cut(entry["collection"]["title"], args)])
            if move and move["state"] == read_next_action.RECORDS_QUERY:
                trimmed["next_action"] = move
        if isinstance(trimmed.get("next_action"), Mapping):
            trimmed["next_action"] = self._move(trimmed, form)

    def _unread(self, trimmed: Mapping[str, Any]) -> Mapping[str, Any] | None:
        """The collection to read next for a name of the turn: the reply opens with its heading, or lost its rows."""
        if not self.named_rows:
            return None
        entries = (trimmed.get("records") or {}).get("entries") or ()
        if entries and entries[0]["state"] != "header":
            return None
        # A heading that holds the name is read by its own call, also where a later collection shows a row.
        named = next((entry for entry in entries[:1] if (entry.get("matched") or {}).get("title")),
                     self.forms["records"][0]["entries"][0])
        shown = [entry["collection"]["ref"] for entry in entries if entry.get("rows")]
        return None if named["collection"]["ref"] in shown else named

    def _choices(self, trimmed: Mapping[str, Any]) -> str:
        """Where the choices of an ambiguous message are, in the words of the summary; nothing when the reply holds none."""
        # `anchors` repeats the choices that `ambiguity` lists, so the first of the two that has any is the whole list.
        listed = [(len(_items(self.packet.get(name), name)), len(_items(trimmed.get(name), name)))
                  for name in _MOVE_BLOCKS[_AMBIGUOUS]]
        if not any(held for _, held in listed):
            return ""
        return _CHOICES_HERE if next(held == found for found, held in listed if found) else _CHOICES_SOME

    def _move(self, trimmed: dict[str, Any], form: int) -> dict[str, Any]:
        """The next step for what the reply still holds."""
        released = trimmed["next_action"]
        if released.get("state") == read_next_action.RECORDS_QUERY and "title" in (released.get("args") or {}):
            return dict(released)
        if form >= _SHORT and released.get("state") == _AMBIGUOUS and not _points_nowhere(released, trimmed):
            tool = capabilities.active_spell_call("activate_context", {})[0]
            chosen = {"tool": tool, "say": f"Call {tool} again with `anchor` set to the ref you mean."}
        elif form >= _SHORT:
            chosen = self._again(short=True)
        elif not _points_nowhere(released, trimmed):
            chosen = dict(released)
            skills, held = self.packet.get("skills"), trimmed.get("skills")
            if released.get("state") == _SKILLS and held != skills and _known_skills(skills) > len(held.get("turn_items") or ()):
                chosen["say"] = chosen["say"].replace(read_next_action.SKILLS_LISTED, _SKILLS_SOME, 1)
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

    def _again(self, *, short: bool = False) -> dict[str, Any]:
        command = "activate_context" if self.grows else "search_memory"
        tool = capabilities.active_spell_call(command, {})[0]
        if short:
            return {"tool": tool, "say": "Ask again with more max_chars." if self.grows else f"Search with {tool}."}
        call = capabilities.active_call_text(command, {})
        say = (f"Call {call} again with the same turn and a larger max_chars for what this reply left out." if self.grows
               else f"Use {call} for what this reply left out.")
        return {"state": "reply_cut", "tool": tool, "say": say}


def _found_no_room(packet: Mapping[str, Any]) -> bool:
    """Whether the engine found leads for the turn and had no room for any, as its own limits say."""
    return (
        recall_summary._LIMIT_DID_NOT_FIT in (packet.get("limits") or ())  # noqa: SLF001
        and any(entry.get("reason") == "budget" for entry in recall_summary._missing_entries(packet))  # noqa: SLF001
        and not any(_items(packet.get(name), name) for name in _REACHED)
    )


def _forms(name: str, block: Any, rest: str) -> list[dict[str, Any]]:
    """The forms of a block that shortens by form, the shortest first; none for any other block.

    `rest` ends each shorter form of the policy: it says where the rest is. The shortest one stands here without the key
    `durable`, which has a step of its own.
    """
    if name == "records":
        if named := _found_by_name(block):
            entries, entry = block["entries"], named[0]
            header = {key: entry[key] for key in ("collection", "matched", "reached_by")}
            args = {"action": "find_title", "collection": entry["collection"]["ref"], "title": entry["matched"]["title"]}
            header.update(state="header", summary=f"Read the matches with {capabilities.active_call_text('record_memory', args)}.")
            # One collection more in each form, so they go one at a time from the end. The block itself is the last form.
            shorter = [[header], *(named[:count] for count in range(1, len(named) + 1) if count < len(entries))]
            return [*({"entries": held, "state": "partial", "omitted": block.get("omitted", 0) + len(entries) - len(held)}
                      for held in shorter), block]
    if name == _POLICY:
        lead = prominence.capture_lead(block["disposition"])
        if setting := block.get("link_acceptance"):
            # A second setting of the owner: without it, "save without asking" would seem to allow accepting relations.
            lead = {**lead, "say": f"{lead['say']} {prominence.link_lead(setting)}"}
        shorter = (lead,
                   {key: value for key, value in block.items() if key != prominence.CAPTURE_RULES_KEY})
        return [{**form, "say": form["say"] + rest} for form in shorter if form != block] + [block]
    if name == _RULES and not _items(block, name):
        # No rule is in force, or none could be read: the text on how to use a rule has none to serve. Every other
        # field stays, an empty one too, because "none" and "not checked" must not look like a missing field.
        short = {key: value for key, value in block.items() if key != "about"}
        return [short, block] if short != block else [block]
    if name == "records":
        return _row_forms(block)[0]
    return []


def _row_forms(block: Mapping[str, Any]) -> tuple[list[Mapping[str, Any]], int]:
    """The forms of a block of rows, the shortest first and the block itself last, and the level up to which a reached
    collection keeps its first rows. No forms for a block that no row stands in.

    Each form holds all that the one before holds, so a reply that gets room back never loses a row for it: one row of
    the first collection that has rows, then `_FEW` of it, then `_FEW` of each of the first `_FEW` such collections, then
    one collection more in full, and what holds no row last.
    """
    entries = block.get("entries", [])
    rowed = [place for place, entry in enumerate(entries) if entry.get("rows") and entry.get("collection")]
    if not rowed:
        return [], 0
    rest = [place for place in range(len(entries)) if place not in rowed]
    first = [[(rowed[0], 1)], [(rowed[0], _FEW)], [(place, _FEW) for place in rowed[:_FEW]]]
    held: dict[int, int | None] = {}
    forms: list[Mapping[str, Any]] = []
    few = 0
    for step, more in enumerate((*first, *([(place, None)] for place in (*rowed, *rest)))):
        held.update(more)
        kept = [entries[at] if rows is None else _first_rows(entries[at], rows) for at, rows in sorted(held.items())]
        form = block if kept == entries else {
            "entries": kept, "state": "partial", "omitted": block.get("omitted", 0) + len(entries) - len(kept)}
        if not forms or form != forms[-1]:
            forms.append(form)
        if step < len(first):
            few = len(forms)
        if form is block:
            break
    return forms, few


def _first_rows(entry: Mapping[str, Any], count: int) -> Mapping[str, Any]:
    """`entry` with the first `count` rows of its own order, and before its own words that only these are here: so what
    it says of the rows, its cautions and its call stand. The whole entry where that is no longer."""
    if len(entry["rows"]) <= count:
        return entry
    left = (entry.get("left_out") or {}).get("rows", 0) + len(entry["rows"]) - count
    only = f"Cut to fit: only the first {count} of these rows {'is' if count == 1 else 'are'} here."
    cut = {**entry, "rows": entry["rows"][:count], "truncated": True,
           "left_out": {**(entry.get("left_out") or {}), "rows": left},
           "summary": f"{only} {entry.get('summary', '')}".strip()}
    return cut if text_chars(cut) < text_chars(entry) else entry


def _found_by_name(block: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The collections of a block of rows that show a row found by its name. Where none shows one, the first that holds the
    name: its call is all that the reply says of the row. The other headings go with the rest of the block."""
    named = [entry for entry in block.get("entries", []) if (entry.get("matched") or {}).get("title")]
    return [entry for entry in named if entry.get("rows")] or named[:1]


def _items(block: Any, name: str) -> list[tuple[str, int]]:
    """The places of a block's items in the order that they are kept; a block without a list has none."""
    if isinstance(block, list):
        return [("", index) for index in range(len(block))]
    if not isinstance(block, Mapping):
        return []
    items = [(key, index) for key in _LISTS.get(name, ()) if isinstance(block.get(key), list)
             for index in range(len(block[key]))]
    if name == "task_context" and (block.get("methods") or {}).get("items"):
        # The leads are read by the owner's approaches for the task, but none of those is a lead.
        items.insert(1, _APPROACHES)
    return items


def _found_in_map(block: Any) -> list[int]:
    """The places in the map of the lists whose line carries a row: the turn named the list or a value in a row."""
    items = block.get("items") if isinstance(block, Mapping) else None
    return [place for place, item in enumerate(items or ())
            if item.get("kind") == context_catalogue.KIND_COLLECTION
            and (item.get("state") or {}).get("source") == working_set_state.RECORDS]


def _selected(entry: Mapping[str, Any]) -> bool:
    """Whether the message itself put the profile in the block, and not a working subject or a profile below it."""
    basis = entry.get("basis")
    # nosemgrep: ep-word-set -- the closed routes of `domain_profiles.Reading.basis_of`.
    return bool(basis) and basis.get("route") not in ("subject", "ancestor")


def _reached_counts(packet: Mapping[str, Any]) -> tuple[int, int]:
    """How many blocks that the turn reached a packet holds, and how many items and rows are in them."""
    rows = sum(len(entry.get("rows") or ()) for name in _ROWS for entry in (packet.get(name) or {}).get("entries") or ())
    return sum(bool(packet.get(name)) for name in _REACHED), rows + sum(len(_items(packet.get(name), name)) for name in _REACHED)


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
        items = _items(block, name)
        return _APPROACHES in items if action.get("state") == _METHOD else bool(items)

    blocks = _MOVE_BLOCKS.get(str(action.get("state")), ())
    return bool(blocks) and not any(holds(name) for name in blocks)


def _marks(block: Any) -> bool:
    """Whether the agenda marks rows for the agent to raise."""
    return isinstance(block, Mapping) and "raise_rule" in block


def _raised(row: Any) -> bool:
    """Whether the agenda marks this row. The rows of some parts are bare titles."""
    return isinstance(row, Mapping) and bool(row.get("raise"))


def _rows_to_raise(block: Any) -> int:
    """How many rows that the agenda marks it shows."""
    parts = (block.get(part) for part in agenda.PARTS) if isinstance(block, Mapping) else ()
    return sum(_raised(row) for part in parts if isinstance(part, list) for row in part)


def _agenda_in(block: Any, form: int) -> Any:
    """The agenda in a form that keeps the rows to raise: without the other dated rows, then without the agreed
    follow-ups too."""
    if not _marks(block):
        return block
    dated = {part: [row for row in block[part] if _raised(row)] for part in agenda.PARTS if isinstance(block.get(part), list)}
    gone = sum(len(block[part]) - len(rows) for part, rows in dated.items())
    if form == _MARKED:
        short = {key: value for key, value in block.items() if key not in dated}
    else:
        short = {**_agenda_less(block, _AGENDA_COUNTS), "raise_rule": block["raise_rule"]}
    short.pop("cut", None)
    if cut := {**(block.get("cut") or {}), **({"rows": int((block.get("cut") or {}).get("rows") or 0) + gone} if gone else {})}:
        short["cut"] = cut
    short |= {part: rows for part, rows in dated.items() if rows}
    return short if short != dict(block) else block


def _later_rows(block: Any) -> list[tuple[str, int]]:
    """The places of the agenda's rows beyond the day, in the order in which they come back: that of the block's own parts.
    A part without rows is one place, and the first follow-up brings the rule on when to raise them. Follow-ups that the
    engine released as a count alone have none here."""
    places: list[tuple[str, int]] = []
    counted = _follow_ups_counted(block)
    for name, part in block.items() if isinstance(block, Mapping) else ():
        if name not in _AGENDA_DAY and part != counted:
            rows = part.get("rows") if isinstance(part, Mapping) else part
            if not isinstance(rows, list) or not rows:
                places.append((name, 0))
                continue
            # A row to raise never leaves by a step, so it takes no place.
            places += [(name, index) for index in range(sum(not _raised(row) for row in rows))]
    return places


def _day_in_short(block: Any) -> Any:
    """The agenda with its rows for the day in their short form."""
    if not isinstance(block, Mapping):
        return block
    return {name: [
                row if _raised(row) else {key: row[key] for key in _DAY_ROW if key in row} for row in part
            ] if name in _DAY_ROWS else part
            for name, part in block.items()}


def _follow_ups_counted(block: Any) -> dict[str, Any] | None:
    """The agenda's agreed follow-ups as the engine releases them without a row: how many, and when never to raise them."""
    part, counts = (block.get(agenda.AGREED_UNDATED), block.get("counts")) if isinstance(block, Mapping) else (None, None)
    count = counts.get(agenda.AGREED_UNDATED) if isinstance(counts, Mapping) else None
    if not count or not isinstance(part, Mapping):
        return None
    short = {"more": count, "put_off": part.get("put_off"), "move": agenda.MOVE_ALONE}
    return {name: value for name, value in short.items() if value}


def _agenda_less(
    block: Any, kept: Collection[str], later: Sequence[tuple[str, int]] = (), counted: Mapping[str, Any] | None = None,
    *, marked: bool = False,
) -> Any:
    """The agenda with only the fields in `kept` and the rows in `later`, or as it is when it has no other. The rows that
    leave join its count of cut rows. Agreed follow-ups without a row stay as `counted`, or leave with their count, which
    may only travel with a rule."""
    if not isinstance(block, Mapping) or set(block) <= set(kept):
        return block
    short, rows, stay = {}, 0, Counter(name for name, _ in later)
    for name, part in block.items():
        count = stay[name]
        if name in kept:
            short[name] = part
        elif isinstance(part, list):
            raised = marked and any(_raised(row) for row in part)
            if count or raised:
                others = itertools.count()
                short[name] = [row for row in part if (marked and _raised(row)) or next(others) < count]
        elif count:
            short[name] = _fewer_follow_ups(part, count)
        if name in agenda.PARTS and isinstance(part, list):
            rows += len(part) - len(short.get(name, ()))
    if counted and agenda.AGREED_UNDATED not in short:
        short[agenda.AGREED_UNDATED] = counted
    if isinstance(short.get("counts"), Mapping) and agenda.AGREED_UNDATED not in short:
        short["counts"] = {name: count for name, count in short["counts"].items() if name != agenda.AGREED_UNDATED}
    if rows:
        short["cut"] = {"rows": int((block.get("cut") or {}).get("rows") or 0) + rows}
    return block if short == block else short


def _fewer_follow_ups(part: Any, count: int) -> Any:
    """The agreed follow-ups with their first `count` rows, and the others in the part's own counts of what it lacks."""
    rows = part.get("rows") if isinstance(part, Mapping) else None
    if not isinstance(rows, list) or len(rows) <= count:
        return part
    short = {**part, "rows": rows[:count], "more": int(part.get("more") or 0) + len(rows) - count}
    # The part names each plan of the rows that it lacks. A ready call for one plan stays, and so does a part that has
    # rows left out and names no plan.
    read = part.get("read") or ({} if part.get("more") else {"plans": {}})
    lost = Counter(row["in"] for row in rows[count:] if row.get("in"))
    if lost and isinstance(read.get("plans"), Mapping):
        short["read"] = {**read, "plans": dict(Counter(read["plans"]) + lost)}
    return short


def _agenda_shows(was: Mapping[str, Any], now: Mapping[str, Any], form: int) -> str:
    """What a reply says of the agenda that it cut from `was` to `now`, in place of the engine's sentence on its items."""
    if form >= _COUNTS:
        shows = _LIMIT_AGENDA_COUNTS
    else:
        # A row for the day that was not there as it stands is one in its short form.
        short = any(row not in was.get(name, ()) for name in _DAY_ROWS for row in now.get(name) or ())
        later = _later_rows(now)
        if _marks(now):
            lost = _dated_rows(now) < _dated_rows(was) or bool(_follow_up_rows(was) and not _follow_up_rows(now))
            shows = _LIMIT_AGENDA_MARKED if lost else recall_summary._LIMIT_PLANNING_AGENDA  # noqa: SLF001
            shows += _LIMIT_AGENDA_UNMARKED_NO_DATES * short
        elif not later:
            shows = _LIMIT_AGENDA_TITLES if short else _LIMIT_AGENDA_DAY
        else:
            # Where every row is there, the engine's sentence holds.
            shows = recall_summary._LIMIT_PLANNING_AGENDA if later == _later_rows(was) and short else _LIMIT_AGENDA_SOME  # noqa: SLF001
            shows += _LIMIT_AGENDA_NO_DATES * short
    if len({bool((block.get("counts") or {}).get(agenda.AGREED_UNDATED)) for block in (was, now)}) > 1:
        shows = shows.replace(_AGENDA_REST, "")
    return shows


def _follow_up_rows(block: Mapping[str, Any]) -> Any:
    """The rows of the agenda's agreed follow-ups; nothing where the part is gone or stands as a count."""
    part = block.get(agenda.AGREED_UNDATED)
    return part.get("rows") if isinstance(part, Mapping) else part


def _dated_rows(block: Mapping[str, Any]) -> int:
    """How many dated rows the agenda shows."""
    return sum(len(block[part]) for part in agenda.PARTS if isinstance(block.get(part), list))


def _agenda_said(sentence: str, shows: str) -> str:
    """A limit that says which of a plan's items the agenda shows, for an agenda that `shows` less."""
    whole, _, tail = recall_summary._LIMIT_PLANNING_AGENDA.partition("<names>")  # noqa: SLF001
    before, found, rest = sentence.partition(whole)
    names, ended, after = rest.partition(tail)
    return before + shows.replace("<names>", names) + after if found and ended else sentence


# --------------------------------------------------------------------------- #
# The standing lines
# --------------------------------------------------------------------------- #


def _page(line: Mapping[str, Any]) -> str:
    """The reference of the page that a line stands on."""
    return str(line.get("ref") or "").partition("#")[0]


def _first_half(lines: list[dict[str, Any]], room: int) -> int:
    """How many lines, from the first, take at most `room` characters as the stance's own bound counts them; one at least."""
    used = list(itertools.accumulate(len(stance.item_line(line)) + 1 for line in lines))
    return max(sum(chars <= room for chars in used), min(len(lines), 1))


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


def _unattest(trimmed: dict[str, Any], cut: list[str]) -> None:
    """Take back each claim that the caller holds a block which the reply cut, so that a later reply serves it."""
    from . import working_set_runtime

    if isinstance(trimmed.get("continuity"), str):
        trimmed["continuity"] = working_set_runtime.without_attestations(trimmed["continuity"], cut)
    if "map" in cut and isinstance(trimmed.get("generation"), Mapping):
        trimmed["generation"] = {key: value for key, value in trimmed["generation"].items() if key != "map_generation"}


# --------------------------------------------------------------------------- #
# The turn's own skills
# --------------------------------------------------------------------------- #


def _own_skills(packet: Mapping[str, Any], turn: str, own_chars: int) -> list[dict[str, Any]]:
    """The skills and collections of the catalogue that are about this turn, the surest first.

    First those that the engine named for the turn. Then, within `own_chars`, those whose page the turn reached, and
    those that share the turn's words, the most shared first. The catalogue itself does not depend on the turn, so a
    listed item carries no mark that it fits.
    """
    from .working_set_runtime import content_stems

    block = packet["skills"]
    own = [dict(item) for item in block.get("turn_items") or () if isinstance(item, Mapping)]
    taken = {(item.get("kind"), item.get("name")) for item in own}
    listed = [item for item in block.get("items") or () if isinstance(item, Mapping)]
    names = block.get("names") if isinstance(block.get("names"), Mapping) else {}
    listed += [{"kind": kind, "name": name} for kind, group in names.items() for name in group or ()]
    reached = {ref.partition("#")[0] for name in _REACHED for ref in _refs(packet.get(name))}
    words = set(content_stems(turn))

    def shared(item: Mapping[str, Any]) -> int:
        text = " ".join(str(item.get(key) or "") for key in ("name", "summary", "when"))
        return len(words.intersection(content_stems(text)))

    ranked = sorted(
        ((item.get("ref") in reached, shared(item), item) for item in listed),
        key=lambda found: found[:2], reverse=True,
    )
    room = own_chars - sum(map(text_chars, own))
    for is_reached, count, item in ranked:
        size = text_chars(item)
        if not (is_reached or count) or size > room or (item.get("kind"), item.get("name")) in taken:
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


def _known_skills(block: Mapping[str, Any]) -> int:
    """How many skills and collections the catalogue lists, names or counts."""
    names = block.get("names") if isinstance(block.get("names"), Mapping) else {}
    return len(block.get("items") or ()) + sum(len(group or ()) for group in names.values()) + int(block.get("omitted") or 0)


def _own_block(block: Mapping[str, Any], own: list[dict[str, Any]]) -> dict[str, Any]:
    """The skills block with the turn's own items, and the rest as a count with the calls that list or find them."""
    rest = _known_skills(block) - len(own)
    note = [str(block["note"])] if block.get("note") else []
    if rest > 0:
        whole = capabilities.active_call_text("activate_context", {"turn": "<turn>", "response_detail": "full"})
        one = capabilities.active_call_text("search_memory", {"query": "<task>"})
        note.append(f"{rest} more skills and collections not listed: {whole} lists them, {one} finds one.")
    kept = {key: value for key, value in block.items()
            if key not in ("items", "names", "omitted", "generation", "turn_items", "note", "advice", "names_advice")}
    if own:
        if "advice" in block:
            kept["advice"] = block["advice"]
        if "names_advice" in block and any(not item.get("ref") for item in own):
            kept["names_advice"] = block["names_advice"]
        kept["turn_items"] = own
    if note:
        kept["note"] = " ".join(note)
    return kept


def bounds(vault_root: Path) -> dict[str, int]:
    """The vault's own bounds that `fit` takes: on the items that a catalogue names for a turn, and on half a stance."""
    from . import activation_conventions

    budget = activation_conventions.load_conventions(vault_root).conventions.budget
    return {"own_chars": int(budget("skills_turn_max_chars") or 0), "stance_half": int(budget("stance_max_chars") or 0) // 2}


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
