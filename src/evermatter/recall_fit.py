"""Fit the compact connector reply of a recall to the caller's `max_chars` (OpenSpec fit-recall-replies-to-their-size).

`max_chars` bounds what an engine puts in the packet. The skills list, the saving policy, the rows and the notices have
bounds of their own beside it, so the reply came out longer than its caller asked. The fit runs after the engine, the
release and the projection's own choices, on the released packet alone: it reads the blocks' wire shapes and nothing
that one engine only could tell it.

What rides on every call yields first, and what this turn reached stays longest. A reply that already fits is
returned as it is.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from . import agenda, capabilities, read_next_action, recall_summary

#: The reply's field that names each block the fit cut, in part or whole.
OMITTED = "omitted"

#: How far a step cuts its block: to the turn's own skills, to one of them, or away. Only the skills block has stages.
_OWN, _ONE, _GONE = "own", "one", "gone"
#: The optional blocks in the order they yield, first to go first. A block that this names nowhere goes before all of
#: them. What rides on every call goes before what the turn reached: the owner reads the first again on any call.
_STEPS: tuple[tuple[str, str], ...] = (
    ("owner_page", _GONE), ("later_turns", _GONE), ("related", _GONE), ("anchors", _GONE), ("learning", _GONE),
    ("domain_registers", _GONE), ("skills", _OWN), ("map", _GONE), ("stance", _GONE),
    # These two come once, not on every call: behind the map, which fills any room, neither would ever arrive.
    ("vocabulary_delta", _GONE), ("episode_due", _GONE),
    ("capture_policy", _GONE), ("domain_profiles", _GONE), ("relevant_due_refs", _GONE), ("skills", _ONE),
    ("records", _GONE), ("subject_records", _GONE), ("positions", _GONE), ("task_context", _GONE),
    ("skills", _GONE), ("standing_rules", _GONE), ("ambiguity", _GONE), ("turn_slice", _GONE),
)
#: The blocks that hold what this turn reached.
_REACHED = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "records", "subject_records", "positions", "task_context", "standing_rules", "ambiguity", "turn_slice",
})
#: The fields that no step cuts: they carry identity, permissions, recovery and exact status.
_STATUS = frozenset({  # nosemgrep: ep-word-set -- closed wire fields of the activation reply.
    "user_summary", "limits", "next_action", "intent_resolution", "abstained", "abstention", "agenda",
    "capture_scopes", "pending_write_refs", "unsettled_writes", "served_context_id", "continuity", "notice",
})
#: The lists that a block shortens from the end before it goes: the projection's own, and the rows' whole entries.
_LISTS: Mapping[str, tuple[str, ...]] = {
    **{name: lists for name, lists in recall_summary._BLOCK_ITEM_LISTS.items() if name != "skills"},  # noqa: SLF001
    "records": ("entries",), "subject_records": ("entries",),
}

#: The forms of the status, each shorter than the one before and holding its changes too. A shorter one serves only
#: when it lets the reply hold more of what `_Cutting.wants` counts: the whole status; the agenda as its counts; short
#: limits and next step; a short summary and no thread; and no list of names.
_WHOLE, _COUNTS, _SHORT, _THREADLESS, _BARE = range(5)
#: What the agenda keeps as counts. The agreed follow-ups' count leaves with the rule that it may only travel with.
_AGENDA_COUNTS = ("available", "reason", "day", "counts", "cut", "unchecked")  # nosemgrep: ep-word-set -- closed fields of the agenda block.

_SAYS_CUT = "This reply was cut to fit."
_LIMIT_CUT = "This reply was cut to fit max_chars. What `omitted` names may still be in memory: "
_LIMIT_CUT_GROW = "ask again with a larger max_chars, or use search_memory."
_LIMIT_CUT_FULL = "use search_memory for it."
_LIMIT_SETTINGS = "Read memory_settings before an unasked save."
_SHORT_SAYS = "Cut short to fit."
_SHORT_LIMIT = "More may still be in memory."
_SHORT_RESET = "Discard the skills and approaches you hold. "
_RESET = "method_reset"

#: The blocks whose items a move tells the agent to use. A move that this does not name stands on its own.
_MOVE_BLOCKS: Mapping[str, tuple[str, ...]] = {  # nosemgrep: ep-word-dict -- closed states of the read-next-action contract.
    "skill_check": ("skills",), "task_read": ("task_context",), "method_selected": ("task_context",),
    "review_due": ("stance",), "ambiguous": ("ambiguity", "anchors"), "related": ("related",),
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
    """Characters of the JSON text that the connector sends for `reply`: keys and escapes included."""
    from fastmcp.tools.base import default_serializer

    return len(default_serializer(reply))


def added_chars(add: Callable[[dict[str, Any]], Any]) -> int:
    """Characters that `add` puts on a recall reply after the fit."""
    probe = {"user_summary": "."}
    return text_chars(add(probe)) - text_chars(probe)


def fit(
    packet: dict[str, Any], appended: Mapping[str, Any], limit: int, *,
    turn: str = "", own_chars: int = 0, grows: bool = True,
) -> Fitted | None:
    """The compact reply of the released `packet` with the seam's `appended` fields, within `limit` characters.

    `own_chars` bounds the skills that the fit itself finds for the `turn`, and `grows` says whether the caller could
    ask for more characters. None means that even the shortest status does not fit.
    """
    reply = recall_summary.project(packet) | dict(appended)
    if text_chars(reply) <= limit:
        return Fitted(packet, reply)
    work = _Cutting(packet, reply, dict(appended), limit, turn=turn, own_chars=own_chars, grows=grows)
    best: Fitted | None = None
    held = -1
    for form in (_WHOLE, _COUNTS, _SHORT, _THREADLESS, _BARE):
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
        self, packet: dict[str, Any], reply: Mapping[str, Any], appended: dict[str, Any], limit: int, *,
        turn: str, own_chars: int, grows: bool,
    ) -> None:
        self.packet, self.appended, self.limit, self.grows = packet, appended, limit, grows
        self.own = _own_skills(packet, turn, own_chars) if "skills" in reply else []
        # Only blocks that the reply carries: one that the projection already left out is not a cut.
        named = [name for name in reply if name in packet and name not in _STATUS]
        self.full = {name: self._fullest(name) for name in named}
        ordered = dict.fromkeys(name for name, _ in _STEPS)
        self.steps = [(name, _GONE) for name in named if name not in ordered] + [
            step for step in _STEPS if step[0] in self.full]
        self.reached = [name for name in named if name in _REACHED and _items(packet[name], name)]
        #: A fitted reply should hold something that the turn reached, a lead when there is one, and an own skill.
        self.wants = self._held(self.full)

    def _fullest(self, name: str) -> int:
        if name == "skills":
            return max(len(self.own), 1) + 1
        return max(len(_items(self.packet[name], name)), 1)

    def _held(self, levels: Mapping[str, int]) -> int:
        reached = [name for name in self.reached if levels[name]]
        return bool(reached) + ("task_context" in reached) + bool(self.own and levels["skills"])

    def _floor(self, name: str, how: str) -> int:
        if how == _OWN:
            return max(len(self.own), 1)
        return int(how == _ONE and bool(self.own))

    def fitted(self, form: int) -> tuple[Fitted, int] | None:
        """The fullest reply with this form of the status, and how much of what is wanted it holds."""
        low, high = 0, len(self.steps)
        if not self._fits(self._compose(self._after(high), form)):
            return None
        while low < high:  # the fewest steps that fit
            middle = (low + high) // 2
            if self._fits(self._compose(self._after(middle), form)):
                high = middle
            else:
                low = middle + 1
        levels = self._after(low)
        # Put back what still fits, the most wanted first: a block's items from the front, and whole blocks where a
        # large one left room. The last step is the block that this shortens.
        for index in range(low - 1, -1, -1):
            name = self.steps[index][0]
            levels[name] = self._raised(levels, name, self._after(index)[name], form)
        return self._compose(levels, form), self._held(levels)

    def _after(self, count: int) -> dict[str, int]:
        levels = dict(self.full)
        for name, how in self.steps[:count]:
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
        cut = [name for name in dict.fromkeys(name for name, _ in self.steps) if levels[name] < self.full[name]]
        trimmed: dict[str, Any] = {}
        for name, value in self.packet.items():
            if name not in levels:
                trimmed[name] = value
            elif levels[name]:
                trimmed[name] = value if levels[name] == self.full[name] else self._at(name, value, levels[name])
        if form >= _COUNTS and (counts := _agenda_counts(trimmed.get("agenda"))) is not None:
            trimmed["agenda"] = counts
            cut.append("agenda")
        dropped = [name for name, last in (("continuity", _THREADLESS), ("served_context_id", _THREADLESS),
                                           ("capture_scopes", _BARE)) if form >= last and name in trimmed]
        for name in dropped:
            del trimmed[name]
        cut += dropped
        appended = {key: value for key, value in self.appended.items()
                    if not (key == "update_notice" and form >= _THREADLESS)}
        if cut:
            _unattest(trimmed, cut)
            self._say(trimmed, cut, form)
        named = {OMITTED: cut} if cut and form < _BARE else {}
        return Fitted(trimmed, recall_summary.project(trimmed) | named | appended, tuple(cut))

    def _at(self, name: str, block: Any, level: int) -> Any:
        """`block` with its first `level` items."""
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
        if type(block.get("omitted")) is int:
            # The block's own count of what it lacks; `domain_profiles` holds names there, which the reply's list covers.
            short["omitted"] = block["omitted"] + len(items) - len(kept)
        return short

    def _say(self, trimmed: dict[str, Any], cut: list[str], form: int) -> None:
        """Say in the summary, the limits and the next step that the reply was cut, and nothing that is no longer so."""
        from . import serving_vault

        suffix = serving_vault.summary_suffix(mark_read_only=True)
        summary = str(trimmed.get("user_summary") or "").removesuffix(suffix).strip()
        settings = "capture_policy" in cut or "capture_scopes" in cut
        if form < _THREADLESS:
            summary = f"{summary} {_SAYS_CUT}".strip()
        elif not trimmed.get("abstained"):
            # An abstention's own sentence says why nothing was searched, so it stays.
            summary = _SHORT_SAYS
        if form < _SHORT:
            limits = [_LIMIT_CUT + (_LIMIT_CUT_GROW if self.grows else _LIMIT_CUT_FULL)]
            limits += [_LIMIT_SETTINGS] if settings else []
            whole_rows = recall_summary._LIMIT_INCOMPLETE_BEYOND_RECORDS.partition("<names>")[0]  # noqa: SLF001
            for sentence in trimmed.get("limits") or ():
                if "records" in cut and sentence.startswith(whole_rows):
                    sentence = recall_summary._LIMIT_INCOMPLETE_RECORDS  # noqa: SLF001
                if sentence != recall_summary._LIMIT_DID_NOT_FIT:  # noqa: SLF001 - the first sentence says it
                    limits.append(sentence)
        else:
            limits = [_SHORT_LIMIT, *([_LIMIT_SETTINGS] if settings else [])]
        trimmed["user_summary"] = f"{summary} {suffix}"
        trimmed["limits"] = limits
        if isinstance(trimmed.get("next_action"), Mapping):
            trimmed["next_action"] = self._move(trimmed, form)

    def _move(self, trimmed: dict[str, Any], form: int) -> dict[str, Any]:
        """The next step for what the reply still holds."""
        released = trimmed["next_action"]
        if form >= _SHORT:
            chosen = self._again(short=True)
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

    def _again(self, *, short: bool = False) -> dict[str, Any]:
        command = "activate_context" if self.grows else "search_memory"
        tool = capabilities.active_spell_call(command, {})[0]
        if short:
            return {"tool": tool, "say": "Ask again with a larger max_chars." if self.grows else f"Search with {tool}."}
        call = capabilities.active_call_text(command, {})
        say = (f"Call {call} again with the same turn and a larger max_chars for what this reply left out." if self.grows
               else f"Use {call} for what this reply left out.")
        return {"state": "reply_cut", "tool": tool, "say": say}


def _items(block: Any, name: str) -> list[tuple[str, int]]:
    """The places of a block's items in the order that they are kept; a block without a list has none."""
    if isinstance(block, list):
        return [("", index) for index in range(len(block))]
    if not isinstance(block, Mapping):
        return []
    # The owner's approaches for the task go with its first lead: they are few, and the leads are read by them.
    first = [("methods", 0)] if name == "task_context" and (block.get("methods") or {}).get("items") else []
    return first + [(key, index) for key in _LISTS.get(name, ()) if isinstance(block.get(key), list)
                    for index in range(len(block[key]))]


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
        return bool(_items(block, name))

    blocks = _MOVE_BLOCKS.get(str(action.get("state")), ())
    return bool(blocks) and not any(holds(name) for name in blocks)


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


def _own_block(block: Mapping[str, Any], own: list[dict[str, Any]]) -> dict[str, Any]:
    """The skills block with the turn's own items, and the rest as a count with the calls that list or find them."""
    names = block.get("names") if isinstance(block.get("names"), Mapping) else {}
    known = len(block.get("items") or ()) + sum(len(group or ()) for group in names.values()) + int(block.get("omitted") or 0)
    rest = known - len(own)
    note = [str(block["note"])] if block.get("note") else []
    if rest > 0:
        whole = capabilities.active_call_text("activate_context", {"turn": "<turn>", "response_detail": "full"})
        one = capabilities.active_call_text("search_memory", {"query": "<task>"})
        note.append(f"{rest} more skills and collections not listed: {whole} lists them, {one} finds one.")
    kept = {key: value for key, value in block.items()
            if key not in ("items", "names", "omitted", "generation", "turn_items", "note", "advice", "names_advice")}
    if own:
        kept["advice"] = block.get("advice")
        if any(not item.get("ref") for item in own):
            kept["names_advice"] = block.get("names_advice")
        kept["turn_items"] = own
    if note:
        kept["note"] = " ".join(note)
    return {key: value for key, value in kept.items() if value is not None}


def own_skills_chars(vault_root: Path) -> int:
    """The vault's own bound on the items that a catalogue names for a turn."""
    from . import activation_conventions

    return int(activation_conventions.load_conventions(vault_root).conventions.budget("skills_turn_max_chars") or 0)
