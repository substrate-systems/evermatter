"""Fit the compact connector reply of a recall to the caller's `max_chars` (OpenSpec fit-recall-replies-to-their-size).

`max_chars` bounds what an engine puts in the packet. The skills list, the saving policy, the rows and the notices have
bounds of their own beside it, so the reply came out longer than its caller asked. The fit runs after the engine, the
release and the projection's own choices, on the released packet alone: it reads the blocks' wire shapes and nothing
that one engine only could tell it.

Long lists shorten to a short page first. Then what rides on every call yields, then the turn's own skills, and what
this turn reached stays longest. The saving policy shortens and never goes. A reply that already fits is returned as it
is.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from . import agenda, capabilities, prominence, read_next_action, recall_pages, recall_summary

#: The guide to next pages takes room from what was found only where it is at most one part in so many of the reply.
GUIDE_SHARE = 20

#: The reply's field that names each block the fit cut, in part or whole.
OMITTED = "omitted"

#: How far a step cuts its block: to its form without the text on how to use a rule, to the turn's own skills, to its
#: first lead with the owner's approaches, to that lead alone, or away. `_ABOUT` does so where no rule is in force. `_USE`
#: does so for every other rules block, and leaves one sentence of the text beside a rule. `_NO_RULE` takes away a block
#: without a rule, and leaves one with a rule. `_ROW` leaves the rows of the title that the message writes. `_PAGE` leaves
#: the first few items of a list (`recall_pages.MIN_PAGE`).
_ABOUT, _USE, _OWN, _METHODS, _LEAD, _NO_RULE, _GONE = "about", "use", "own", "methods", "lead", "no_rule", "gone"
_ROW, _PAGE = "row", "page"
_POLICY, _RULES = "capture_policy", "standing_rules"
#: The lists whose own counts say what the fit cut of them (`recall_pages`).
_TELLS_ITSELF = ("positions", _RULES, "stance", "map", "domain_profiles", "domain_registers")
#: The optional blocks in the order they yield, first to go first. A block that this names nowhere goes before all of
#: them. What rides on every call goes before what the turn reached: the owner reads the first again on any call.
_STEPS: tuple[tuple[str, str], ...] = (
    (_RULES, _ABOUT),
    # These lists shorten to a short page before the skills and the rows yield, and before any list goes to nothing.
    ("domain_registers", _PAGE), ("map", _PAGE), ("stance", _PAGE), ("domain_profiles", _PAGE), ("turn_slice", _PAGE),
    # The rest of the saving policy is one call away, and stays owed.
    (_POLICY, _GONE),
    ("positions", _PAGE), ("matching_lines", _PAGE), (_RULES, _PAGE), ("task_context", _PAGE),
    ("owner_page", _GONE), ("related", _GONE), ("domain_registers", _GONE),
    ("skills", _OWN), ("map", _GONE), ("stance", _GONE),
    # These come once, not on every call: behind the map, which fills any room, none would ever arrive.
    ("learning", _GONE), ("vocabulary_delta", _GONE), ("episode_due", _GONE),
    ("domain_profiles", _GONE), ("relevant_due_refs", _GONE),
    # An own skill only shares words or a page with the turn, so it costs nothing that the turn reached.
    ("skills", _GONE), (_RULES, _USE),
    ("records", _GONE), ("subject_records", _GONE), ("positions", _GONE), ("matching_lines", _GONE), ("task_context", _METHODS),
    # That no rule is in force is worth a later lead, and never the only one.
    (_RULES, _NO_RULE), ("task_context", _GONE),
    (_RULES, _GONE), ("anchors", _GONE), ("ambiguity", _GONE), ("turn_slice", _GONE),
)
#: The blocks that hold what this turn reached.
_REACHED = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "records", "subject_records", "positions", "matching_lines", "task_context", "standing_rules", "anchors", "ambiguity",
    "turn_slice",
})
#: The owner's approaches for the task, all as one item of `task_context`.
_APPROACHES = ("methods", 0)
#: The blocks of rows, which a page search never finds.
_ROWS = ("records", "subject_records")
#: The fields that no step cuts: they carry identity, permissions, recovery and exact status. `later_turns` comes with
#: the first reply of a conversation alone, and the token of that reply tells the engine not to send it again.
_STATUS = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "user_summary", "limits", "next_action", "intent_resolution", "abstained", "abstention", "agenda",
    "capture_scopes", "pending_write_refs", "unsettled_writes", "served_context_id", "continuity", "notice",
    "later_turns", "paging",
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
#: What the agenda keeps as counts. The agreed follow-ups' count leaves with the rule that it may only travel with.
_AGENDA_COUNTS = ("available", "reason", "day", "counts", "cut", "unchecked")  # nosemgrep: ep-word-set -- closed fields of the agenda block.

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
_LIMIT_AGENDA_MARKED = "The agenda shows only the most urgent items of <names>, and counts the rest."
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

#: The blocks whose items a move tells the agent to use. A move that this does not name stands on its own.
_MOVE_BLOCKS: Mapping[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- closed states of the read-next-action contract.
    _SKILLS: ("skills",), "task_read": ("task_context",), _METHOD: ("task_context",),
    "review_due": ("stance",), _AMBIGUOUS: ("ambiguity", "anchors"), "related": ("related",),
}


class Fitted(NamedTuple):
    """A reply within its size, and the released packet less what the reply left out.

    `packet` is what the delivery records read, so that nothing cut counts as delivered. `cut` names each block that
    the reply holds in part or not at all.
    """

    packet: dict[str, Any]
    reply: dict[str, Any]
    cut: tuple[str, ...] = ()


def text_chars(reply: Any) -> int:
    """Characters of the JSON text that the connector sends for `reply`: keys and escapes included.

    The tool writes it, and the transport writes it again when it adds a line (`authorization_transport`). The two spell
    some numbers differently, so the longer text counts.
    """
    from fastmcp.tools.base import default_serializer

    rewritten = json.dumps(reply, ensure_ascii=False, separators=(",", ":"), default=str)
    return max(len(default_serializer(reply)), len(rewritten))


def added_chars(add: Callable[[dict[str, Any]], Any]) -> int:
    """Characters that `add` puts on a recall reply after the fit."""
    # A fitted summary ends with the vault in brackets, so a line that is added to it brings its own full stop.
    probe = {"user_summary": "(a)"}
    return text_chars(add(probe)) - text_chars(probe)


def fit(
    packet: dict[str, Any], appended: Mapping[str, Any], limit: float, *,
    turn: str = "", own_chars: int = 0, grows: bool = True, policy_in_full: bool = True,
    pager: recall_pages.Pager | None = None,
) -> Fitted | None:
    """The compact reply of the released `packet` with the seam's `appended` fields, within `limit` characters.

    `own_chars` bounds the skills that the fit itself finds for the `turn`, `grows` says whether the caller could ask
    for more characters, and `policy_in_full` whether this call in full detail returns the saving policy. `pager` counts
    what a shortened list still holds, and how to read it. None means
    that the reply needs more room: its status alone does not fit, or it would hold nothing that the turn reached
    although something was found.
    """
    def fitting(room: float) -> Fitted | None:
        return _fitted(packet, appended, room, turn=turn, own_chars=own_chars, grows=grows, policy_in_full=policy_in_full,
                       pager=pager)

    fitted = fitting(limit)
    if fitted is None or not recall_pages.goes_on(fitted.reply):
        return fitted
    guide = {recall_pages.PAGING: recall_pages.guide()}
    if text_chars(fitted.reply | guide) > limit:
        # A reply that is full of lists that go on still says how to read on, unless the guide would take much of it.
        room = text_chars(guide)
        shorter = fitting(limit - room) if room * GUIDE_SHARE <= limit else None
        if shorter is None:
            return fitted
        fitted = shorter
    return fitted._replace(reply=fitted.reply | guide)


def _fitted(packet: dict[str, Any], appended: Mapping[str, Any], limit: float, **options: Any) -> Fitted | None:
    reply = recall_summary.project(packet) | dict(appended)
    if text_chars(reply) <= limit:
        return Fitted(packet, reply)
    if (bare := recall_summary.without_lists(packet)) is not packet:
        # The names of lists are the first to go, before a limit, a row or a lead. They return where the room is left.
        fitted = _fitted(bare, appended, limit, **options)
        for sentence in (recall_summary._LIMIT_WORDS_UNSHOWN, recall_summary._SUMMARY_WORDS_UNSHOWN) if fitted else ():  # noqa: SLF001
            named = recall_summary.reworded(fitted.reply, sentence, bare, packet)
            fitted = fitted._replace(reply=named) if text_chars(named) <= limit else fitted
        return fitted
    work = _Cutting(packet, reply, dict(appended), limit, **options)
    best: Fitted | None = None
    held = (0 if work.reached else -1, False, False)
    for form in _FORMS:
        if form in (_MARKED, _RAISED) and not work.marks:
            continue
        found = work.fitted(form)
        if found is None:
            continue
        candidate, wanted = found
        if wanted > held:
            best, held = candidate, wanted
        if held == work.wants:
            break
    return best


class _Cutting:
    """One reply being cut. Each optional block has a level: its fullest form, fewer items below it, and 0 for none."""

    def __init__(
        self, packet: dict[str, Any], uncut: Mapping[str, Any], appended: dict[str, Any], limit: float, *,
        turn: str, own_chars: int, grows: bool, policy_in_full: bool, pager: recall_pages.Pager | None,
    ) -> None:
        self.pager = pager
        self._cut: dict[tuple[str, int], Any] = {}
        self.packet, self.appended, self.limit, self.grows = packet, appended, limit, grows
        self.own = _own_skills(packet, turn, own_chars) if "skills" in uncut else []
        # Only blocks that the reply carries: one that the projection already left out is not a cut.
        named = [name for name in uncut if name in packet and name not in _STATUS]
        #: The forms of each block that shortens by form, the shortest first: the policy's shortest is status.
        rest = _POLICY_REST if policy_in_full else ""
        self.forms = {name: forms for name in named if (forms := _forms(name, packet[name], rest))}
        self.full = {name: self._fullest(name) for name in named}
        ordered = dict.fromkeys(name for name, _ in _STEPS)
        self.steps = [(name, _GONE) for name in named if name not in ordered] + [
            step for step in _STEPS if step[0] in self.full]
        if "records" in self.forms:
            # A row that the message names by its title is worth every lead but the first, and its call goes last of all.
            self.steps[self.steps.index(("records", _GONE))] = ("records", _ROW)
            first = ("task_context", _GONE)
            self.steps.insert(self.steps.index(first) if first in self.steps else len(self.steps), ("records", _LEAD))
        self.reached = [name for name in named if name in _REACHED and _items(packet[name], name)]
        self.rules = len(_items(packet[_RULES], _RULES)) if _RULES in named else 0
        self.marks = _marks(packet.get("agenda"))
        self.leads = "task_context" in self.reached and _items(packet["task_context"], "task_context")[0] != _APPROACHES
        #: Whether the first form of the records above their call shows a row of the title.
        self.row = "records" in self.forms and bool(self.forms["records"][1]["entries"][0].get("rows"))
        #: The steps of the shortest status, where the first lead yields last: no shorter form is left to make it room.
        gone = ("task_context", _GONE)
        self.last = [("task_context", _LEAD) if step == gone else step for step in self.steps] + [gone] if self.leads else self.steps
        if "records" in self.forms:
            self.steps = [*self.steps, ("records", _GONE)]
            self.last = [*self.last, ("records", _GONE)]
        self.wants = self._held(self.full, _WHOLE)

    def _fullest(self, name: str) -> int:
        if name in self.forms:
            return len(self.forms[name])
        if name == "skills":
            return max(len(self.own), 1) + 1
        items = max(len(_items(self.packet[name], name)), 1)
        # A rules block has one level above its rules: beside its whole text, not only the sentence that replaces it.
        return items + (name == _RULES and len(str(self.packet[name].get("about") or "")) > len(_RULES_USE))

    def _complete(self, name: str) -> int:
        """The level from which a block lacks no content: a rules block may still lack the text that explains it."""
        if name == _RULES:
            return self.rules or 1
        return self.full[name]

    def _hides_rules(self, levels: Mapping[str, int]) -> bool:
        """Whether rules may exist that the reply neither shows nor speaks of in the block's own text."""
        level = levels.get(_RULES)
        if level is None or level == self.full[_RULES]:
            return False
        block = self.packet[_RULES]
        partial = block.get("state") not in ("ready", "empty") or block.get("overflow_refs") or block.get("omitted")
        return level < self.rules or bool(partial)

    def _held(self, levels: Mapping[str, int], form: int) -> tuple[int, bool, bool]:
        """How much a reply holds of what it should, the most wanted first, to compare the forms of the status by.

        That is how many of four it holds: something that the turn reached, the first lead, a rule in force, the row whose
        title the message writes. Then the lead before the others, and an own skill last: it is worth the agenda's rows,
        never a marked one or the words of the status, and it never stands in for a find.
        """
        reached = [name for name in self.reached if levels[name]]
        own = bool(self.own and levels["skills"]) and form < (_COUNTS if self.marks else _SHORT) and (
            bool(reached) or not self.reached)
        # The first lead is the block's first item, so any level holds it.
        lead = self.leads and "task_context" in reached
        row = self.row and levels["records"] > 1
        return bool(reached) + lead + (_RULES in reached) + row, lead, own

    def _floor(self, name: str, how: str) -> int:
        if how == _NO_RULE:
            return self.full[name] if self.rules else 0
        if how == _ABOUT:
            return 1 if self.packet[name].get("state") == "empty" else self.full[name]
        if how == _USE:
            return self._complete(name)
        if how == _PAGE:
            return min(self.full[name], recall_pages.MIN_PAGE)
        if name == _POLICY:
            return 1
        if how == _METHODS:
            return 2 if self.leads and _APPROACHES in _items(self.packet[name], name) else 1
        if how == _LEAD:
            return 1
        if how == _ROW:
            return 2
        return max(len(self.own), 1) if how == _OWN else 0

    def fitted(self, form: int) -> tuple[Fitted, tuple[int, bool, bool]] | None:
        """The fullest reply with this form of the status, and how much of what is wanted it holds."""
        steps = self.last if form == _SHORT else self.steps
        low, high = 0, len(steps)
        if not self._fits(self._compose(self._after(steps), form)):
            return None
        while low < high:  # the fewest steps that fit
            middle = (low + high) // 2
            if self._fits(self._compose(self._after(steps[:middle]), form)):
                high = middle
            else:
                low = middle + 1
        levels = self._after(steps[:low])
        # Put back what still fits, the most wanted first: a block's items from the front, and whole blocks where a
        # large one left room. The last step is the block that this shortens.
        for index in range(low - 1, -1, -1):
            name = steps[index][0]
            levels[name] = self._raised(levels, name, self._after(steps[:index])[name], form)
        return self._compose(levels, form), self._held(levels, form)

    def _after(self, steps: list[tuple[str, str]]) -> dict[str, int]:
        levels = dict(self.full)
        for name, how in steps:
            levels[name] = min(levels[name], self._floor(name, how))
        return levels

    def _raised(self, levels: Mapping[str, int], name: str, to: int, form: int) -> int:
        """The most of `name` that fits beside `levels`, up to `to`."""
        def fits(level: int) -> bool:
            return self._fits(self._compose({**levels, name: level}, form))

        low, high = levels[name], to
        if low >= high or fits(high):
            return max(low, high)
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if fits(middle) else (low, middle)
        return low

    def _fits(self, fitted: Fitted) -> bool:
        return text_chars(fitted.reply) <= self.limit

    def _compose(self, levels: Mapping[str, int], form: int) -> Fitted:
        # The text that a rules block explains itself with is not something left out; a rule or the block itself is.
        cut = [name for name in dict.fromkeys(name for name, _ in self.steps) if levels[name] < self._complete(name)]
        trimmed: dict[str, Any] = {}
        for name, value in self.packet.items():
            if name not in levels:
                trimmed[name] = value
            elif levels[name]:
                trimmed[name] = value if levels[name] == self.full[name] else self._at(name, value, levels[name])
        if form > _WHOLE and (shorter := _agenda_in(trimmed.get("agenda"), form)) is not None:
            left = int((shorter.get("cut") or {}).get("rows") or 0)
            # The counts alone name no row that a next page could start behind.
            paged = self.pager is not None and form < _COUNTS
            trimmed["agenda"] = self.pager.stamped("agenda", shorter, left) if paged else shorter
            cut.append("agenda")
        if form == _SHORT:
            # The smallest reply has no room for a next page's value beside its find: `omitted` names the list instead.
            trimmed = {name: recall_pages.bare(value) if name in recall_pages.LISTS else value for name, value in trimmed.items()}
        appended = {key: value for key, value in self.appended.items() if not (key == "update_notice" and form == _SHORT)}
        # A shortened list that counts what it lacks and names its next page needs no other word about it.
        told = [name for name in cut if name not in _TELLS_ITSELF or recall_pages.MORE not in (trimmed.get(name) or {})]
        if cut:
            _unattest(trimmed, cut)
        # The policy is no part of memory: `omitted` names it, and the token leaves the rest of it owed.
        if form == _SHORT or set(told) - {_POLICY}:
            self._say(trimmed, told, form)
        if self._hides_rules(levels) and (_RULES in told or _RULES not in cut):
            trimmed["limits"] = [*(trimmed.get("limits") or ()), _LIMIT_RULES]
        named = {OMITTED: told} if told else {}
        return Fitted(trimmed, recall_summary.project(trimmed) | named | appended, tuple(cut))

    def _at(self, name: str, block: Any, level: int) -> Any:
        """`block` in its form of this `level`, or with its first `level` items."""
        if (name, level) not in self._cut:
            self._cut[name, level] = self._shortened(name, block, level)
        return self._cut[name, level]

    def _shortened(self, name: str, block: Any, level: int) -> Any:
        if name in self.forms:
            return self.forms[name][level - 1]
        if name == "skills":
            own = self.own[:level]
            short = _own_block(block, own)
            return self.pager.stamped(name, short, _known_skills(block) - len(own), rows=own) if self.pager else short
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
        if type(block.get("omitted")) is int:
            # The block's own count of what it lacks; `domain_profiles` holds names there, which the reply's list covers.
            short["omitted"] = block["omitted"] + sum(item != _APPROACHES for item in items[level:])
        if self.pager is not None:
            return self.pager.shorter(name, block, short, sum(item != _APPROACHES for item in items[level:]))
        return short

    def _say(self, trimmed: dict[str, Any], cut: list[str], form: int) -> None:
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
            limits = [_LIMIT_CUT + (_LIMIT_CUT_GROW if self.grows else _LIMIT_CUT_FULL), *rows]
            # The first sentence says that not all fitted, and the second covers the rows of an incomplete recall.
            said = (recall_summary._LIMIT_DID_NOT_FIT, *(_INCOMPLETE_ROWS if rows else ()))  # noqa: SLF001
            limits += [_agenda_counted(sentence, trimmed) if "agenda" in cut else sentence
                       for sentence in trimmed.get("limits") or () if not sentence.startswith(said)]
        trimmed["user_summary"] = f"{summary} {suffix}"
        trimmed["limits"] = limits
        shown = any(entry.get("rows") for entry in (trimmed.get("records") or {}).get("entries", ()))
        if "records" in self.forms and "records" in cut and not shown:
            entry = self.forms["records"][0]["entries"][0]
            args = {"action": "find_title", "title": entry["matched"]["title"], "collection": entry["collection"]["ref"]}
            from .records_digest import Cut

            move = read_next_action.move(self.packet, records=[Cut(entry["collection"]["title"], args)])
            if move and move["state"] == read_next_action.RECORDS_QUERY:
                trimmed["next_action"] = move
        if isinstance(trimmed.get("next_action"), Mapping):
            trimmed["next_action"] = self._move(trimmed, form)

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


def _forms(name: str, block: Any, rest: str) -> list[dict[str, Any]]:
    """The forms of a block that shortens by form, the shortest first; none for any other block.

    `rest` ends each shorter form of the policy: it says where the rest is.
    """
    if name == "records":
        entries = block.get("entries", [])
        for entry in entries:
            if title := (entry.get("matched") or {}).get("title"):
                header = {key: entry[key] for key in ("collection", "matched", "reached_by")}
                args = {"action": "find_title", "collection": entry["collection"]["ref"], "title": title}
                call = capabilities.active_call_text("record_memory", args)
                header.update(state="header", summary=f"Read the matches with {call}.")
                alone = {"state": "partial", "omitted": block.get("omitted", 0) + len(entries) - 1}
                return [{"entries": [header], **alone}, *([{"entries": [entry], **alone}] if len(entries) > 1 else []), block]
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
    return []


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


def _agenda_in(block: Any, form: int) -> dict[str, Any] | None:
    """The agenda in this form of the status, or None when the form takes nothing from it."""
    if form >= _COUNTS or not _marks(block):
        return _agenda_counts(block)
    dated = {part: [row for row in block[part] if row.get("raise")] for part in agenda.PARTS if isinstance(block.get(part), list)}
    gone = sum(len(block[part]) - len(rows) for part, rows in dated.items())
    if form == _MARKED:
        short = {key: value for key, value in block.items() if key not in dated}
    else:
        short = {**_agenda_counts(block), "raise_rule": block["raise_rule"]}
    short.pop("cut", None)
    if cut := {**(block.get("cut") or {}), **({"rows": int((block.get("cut") or {}).get("rows") or 0) + gone} if gone else {})}:
        short["cut"] = cut
    short |= {part: rows for part, rows in dated.items() if rows}
    return short if short != dict(block) else None


def _agenda_counts(block: Any) -> dict[str, Any] | None:
    """The agenda without its rows, or None when it shows none. The rows that leave join its count of cut rows."""
    if not isinstance(block, Mapping):
        return None
    rows = sum(len(block[part]) for part in agenda.PARTS if isinstance(block.get(part), list))
    short = {key: value for key, value in block.items() if key in _AGENDA_COUNTS}
    if len(short) == len(block):
        return None
    if isinstance(short.get("counts"), Mapping):
        short["counts"] = {name: count for name, count in short["counts"].items() if name != agenda.AGREED_UNDATED}
    if rows:
        short["cut"] = {"rows": int((block.get("cut") or {}).get("rows") or 0) + rows}
    return short


def _agenda_counted(sentence: str, trimmed: Mapping[str, Any]) -> str:
    """A limit that says which of a plan's items the agenda shows, for an agenda that lost rows."""
    shows, _, tail = recall_summary._LIMIT_PLANNING_AGENDA.partition("<names>")  # noqa: SLF001
    before, found, rest = sentence.partition(shows)
    names, ended, after = rest.partition(tail)
    said = _LIMIT_AGENDA_MARKED if _marks(trimmed.get("agenda")) else _LIMIT_AGENDA_COUNTS
    return before + said.replace("<names>", names) + after if found and ended else sentence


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


def own_skills_chars(vault_root: Path) -> int:
    """The vault's own bound on the items that a catalogue names for a turn."""
    from . import activation_conventions

    return int(activation_conventions.load_conventions(vault_root).conventions.budget("skills_turn_max_chars") or 0)
