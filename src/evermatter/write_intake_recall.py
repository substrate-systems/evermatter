"""The save notices of a compact recall: they say less than elsewhere, and give way to what the turn reached.

A recall that fits a size carries the `unsettled_writes` block and the `save_notice` beside its answer. Both come from
here, once: `RecallNotices.room` measures the text that `RecallNotices.send` puts in the reply, also for the case in which
the transport's last login check withholds the saves' names.

`save_notice` gives a save's title with its reference and its refusal, and the block then gives that reference's redeem
call. For a save that the notice does not name (a queued one, one beyond the notice's limit, every one in Cloud) the
block gives all of it, so a title never stands apart from the reference that its redeem call takes. `user_summary` names
the saves too, because the person hears it. Where another reply offers the shared dismissal, these say that the review
tells how to clear a save.

`LEVELS` are the forms, each shorter than the one before: the refusals go first, then the redeem calls and settle steps,
then the names. The counts, the review route, the sentence to check a save that is not confirmed, the one that keeps old
failures out of other answers and the unknown state are in every form.

`SHORT` is no step of that order. A recall that was cut takes it at once: one sentence stands for both notices, and the
block keeps its numbers, so that the notices do not take the room of what the recall found. The review that the sentence
names has each save with its reason. A full cap, which refuses new saves, adds its own line to the sentence.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any

from . import (
    save_findings,
    serving_vault,
    write_intake,
    write_intake_access,
    write_intake_kept,
    write_intake_notice,
    write_intake_settle,
)

#: Each form leaves out what its name says, and all that the forms before it leave out.
WHOLE, NO_REFUSALS, NO_STEPS, NO_NAMES = LEVELS = range(4)
SHORT = len(LEVELS)
#: No count of saves: beside an answer, where the conversation was told already, or where the size holds nothing beside
#: one. Only the lines about wrong saves stay.
GONE = SHORT + 1
#: Not even those lines: for a size that holds nothing beside them.
NOTHING = GONE + 1

_LANDED = "Saved, but its follow-up failed."
#: The unknown block as a reply carries it: `render_unsettled_writes` takes the sentence for the person out of it.
_UNREAD = {key: value for key, value in write_intake._UNKNOWN_UNSETTLED.items() if key != write_intake._SPOKEN}  # noqa: SLF001
#: Stands for the reference of each save in the one redeem call that a block gives for all of them.
ANY_REF = "<ref>"


@dataclass(frozen=True, slots=True)
class RecallNotices:
    """What one compact recall says of its caller's saves, read once."""

    #: The caller's block as `write_intake` read it; None when it has none.
    block: dict[str, Any] | None
    counts: write_intake_notice.Counts | None
    #: The transport's last login check decides whether the block and the names leave.
    checked: bool
    #: What the reply says of wrong saves, in every form.
    wrong: save_findings.Said = save_findings.Said()

    def takes_short(self) -> bool:
        """Whether a reply that is cut takes `SHORT`.

        Without a notice the sentence has the block's number. That one is true for seven days only where the block leaves
        out what is older, so a login with a save under an older access identifier keeps the whole block then.
        """
        return self._counted(WHOLE) is not None or "coverage" not in (self.block or {})

    def _unread(self) -> bool:
        return bool(self.counts and self.counts.unknown) or (self.block or {}).get("state") == "unknown"

    def _only_past(self) -> bool:
        """Whether every save that the notices count failed longer ago than its window."""
        block = self.block or {}
        if block.get("queued"):
            return False  # A save that waits is news, and only the block counts it.
        if self.counts is not None:
            return write_intake_notice.only_past(self.counts)
        facts = block.get(write_intake._FACTS)  # noqa: SLF001
        return facts is not None and not block.get("saves") and 0 < block.get("failed", 0) <= facts.past

    def told(self) -> str | None:
        """What the notices tell of saves that are not settled, as a digest for the caller's token; None for nothing.

        A save that fails or settles makes another one, so the next reply of the conversation tells of it.
        """
        counts, block = self.counts, self.block or {}
        if self._unread():
            return None
        refs = {str(save.ref) for save in counts.named} if counts is not None else set()
        said = [counts.failed if counts is not None else block.get("failed", 0), counts.unconfirmed if counts is not None else 0,
                block.get("queued", 0), sorted(refs | {str(save.get("ref")) for save in block.get("saves") or ()})]
        return hashlib.sha256(json.dumps(said).encode()).hexdigest()[:16] if any(said) else None

    def whole(self, *, reached: bool, held: str | None) -> int:
        """The form for a reply with room. `held` is the digest that the caller's token carries.

        A message that `reached` nothing may ask about the saves themselves, so it gets the notices whole. Beside an answer
        they come once in a conversation, and failures that are past their window not at all. Saves that could not be read,
        and a full cap, which refuses new saves, are told every time; so is a wrong save, in every form.
        """
        if not reached or self._unread() or (self.counts is not None and self.counts.full):
            return WHOLE
        return GONE if self._only_past() or self.told() in (None, held) else WHOLE

    def _named(self, level: int) -> frozenset[str]:
        """The saves that the notice gives with their references in this form."""
        return frozenset() if self.counts is None or self.counts.unknown or level >= NO_NAMES else frozenset(
            save.ref for save in self.counts.named)

    def _notice(self, level: int, *, released: bool = True) -> str | None:
        if level == NOTHING:
            return None
        wrong = self.wrong.lines if released else self.wrong.without_names
        return "\n".join([*wrong, *filter(None, [self._counted(level, released=released)])]) or None

    def _counted(self, level: int, *, released: bool = True) -> str | None:
        """The notice without the lines about wrong saves, which name none of the block's saves."""
        if self.counts is None or level >= GONE:
            return None
        if level == SHORT:
            return self._short_notice(released)
        # A withheld block titles nothing, and a queued save is none that the notice counts.
        titled = self.block["saves"] if released and level < NO_NAMES and self.block and "saves" in self.block else ()
        found = write_intake_notice.recall_lines(
            self.counts if released else replace(self.counts, named=()),
            refusals=level < NO_REFUSALS, steps=level < NO_STEPS, names=level < NO_NAMES,
            listed=frozenset(save["ref"] for save in titled
                             if save["state"] in (write_intake.FAILED, write_intake_kept.KEPT)))
        return "\n".join(found) or None

    def _short_notice(self, released: bool) -> str | None:
        """The notice in `SHORT`: one sentence, and beside a full cap the line on it."""
        counts = self.counts
        assert counts is not None
        if counts.unknown:
            return write_intake_notice.UNKNOWN_LINE
        said = []
        if counts.failed or counts.unconfirmed:
            landed = sum(save.outcome == write_intake_notice.SAVED_FOLLOW_UP_FAILED for save in counts.named)
            said.append(write_intake_notice.short_line(
                max(counts.failed - landed, 0), counts.unconfirmed,
                (self.block or {}).get("queued", 0) if released else 0, landed=landed,
                past=write_intake_notice.only_past(counts), windowed=counts.windowed))
        if counts.full:
            said.append(write_intake_notice.FULL_LINE)
        return "\n".join(said) or None

    def _block(self, level: int) -> dict[str, Any] | None:
        if self.block is None or level >= GONE:
            return None
        notice = self._counted(level)
        if level == SHORT:
            # A notice that counts no save leaves the sentence to the block.
            return _numbers(self.block, alone=notice in (
                None, write_intake_notice.UNKNOWN_LINE, write_intake_notice.FULL_LINE))
        return _worded(self.block, level, named=self._named(level), alone=notice is None)

    def _add(self, reply: Mapping[str, Any], level: int, *, released: bool) -> dict[str, Any]:
        """`reply` as it is sent with this form, or with what is left of it when the last login check withholds it."""
        if self.block is not None and level < GONE:
            reply = write_intake.render_unsettled_writes(self._block(level) if released else None, reply)
        return write_intake_notice.with_save_notice(reply, self._notice(level, released=released))

    def room(self, level: int) -> int:
        """The characters that `send` and the transport after it add to a reply in this form."""
        from .recall_fit import added_chars

        return max(added_chars(partial(self._add, level=level, released=released))
                   for released in ((True, False) if self.checked else (True,)))

    def send(self, reply: dict[str, Any], level: int) -> dict[str, Any]:
        """`reply` with both notices in this form. A signed login's block waits for the transport's last login check."""
        delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
        if delivery is not None:
            delivery.recall_settled = True
        if not self.checked or delivery is None:
            return self._add(reply, level, released=True)
        delivery.recall_block = self._block(level)
        named = self.wrong.lines != self.wrong.without_names or (self.counts is not None and bool(self.counts.named))
        # The sentence of `SHORT` also loses its queued number, so a text without names can differ too.
        held = self._notice(level, released=False)
        delivery.notice_without_names = (held or "") if named or held != self._notice(level) else None
        return write_intake_notice.with_save_notice(reply, self._notice(level))


def read(vault_root: Path, released: dict[str, Any], *, notice: bool) -> tuple[RecallNotices, dict[str, Any]]:
    """The notices for the recall whose packet `released` is, and that packet without them.

    `notice` is False for a call that takes no `save_notice`.
    """
    from .governance.principal import effective_principal

    who = effective_principal()
    delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
    checked = delivery is not None and who is not None and write_intake_access.needs_authoritative_release(who)
    block = None
    if checked and delivery.unsettled is not None:
        block = delivery.pending_unsettled()
    elif isinstance(sent := released.get("unsettled_writes"), Mapping):
        block = delivery.unsettled_read if delivery is not None else None
        if sent.get("state") == "unknown":
            block = {**sent, write_intake._SPOKEN: ""}  # noqa: SLF001 - as `_UNKNOWN_UNSETTLED` says
        elif block is None and (scopes := write_intake._unsettled_scopes(who)):  # noqa: SLF001
            # Another process released this packet, so its counts are read here once more.
            block = write_intake._pending_unsettled(Path(vault_root), scopes)  # noqa: SLF001
            block = None if block is None else write_intake.for_recall(block)
    counts = write_intake_notice.caller_counts(vault_root, who) if notice else None
    wrong = save_findings.said(vault_root, who, brief=True) if notice else save_findings.Said()
    return RecallNotices(block, counts, checked, wrong), _without(released, block)


def agree(one: Mapping[str, Any], other: Mapping[str, Any]) -> bool | None:
    """Whether the replies of two processes tell one caller the same of the saves, in `save_notice` and `unsettled_writes`.

    None when nobody can say: a process could not read the saves, or its reply had less room or time than the other one.
    What one reply leaves out for that reason is taken out of the other one, and the rest must be equal. So another count,
    another save, or another title or reason for a save that both name is a difference, and so is a text of another form.
    """
    replies = (one, other)
    notices, blocks = ([reply.get(key) for reply in replies] for key in (write_intake_notice.NOTICE_KEY, "unsettled_writes"))
    if notices[0] == notices[1] and blocks[0] == blocks[1]:
        return True
    bare = [save_findings.split(notice) for notice in notices]
    if any(has_wrong for _rest, has_wrong in bare):
        # Of a wrong save only one reply tells, so another one without that line is no difference.
        said = agree(*({**reply, write_intake_notice.NOTICE_KEY: rest} for reply, (rest, _has) in zip(replies, bare, strict=True)))
        return None if said is not False else False
    if any(map(_in_short, notices, blocks)):
        told = [_old_failures(*said) for said in zip(notices, blocks, strict=True)]
        cut = [_cut_sentence(*said) for said in zip(notices, blocks, strict=True)]
        if None in told and (cut[0] != cut[1] or write_intake_notice.UNKNOWN_LINE in notices):
            return None  # The whole words count those saves another way, or one process could not read them.
        # Beside equal numbers the size of the reply alone can have made one of them short.
        return False if None in told or any(_UNTOLD not in pair and pair[0] != pair[1]
                                            for pair in zip(*told, strict=True)) else None
    unread = [block == _UNREAD for block in blocks]
    if any(map(write_intake_notice.in_full, notices)):
        alike = write_intake_notice.agree(*notices), blocks[0] == blocks[1] or (None if any(unread) else False)
        return False if False in alike else None
    mine, its = both = [_Told.read(*said) for said in zip(notices, blocks, strict=True)]
    if mine is None or its is None:
        return False
    # Each list names the same saves in every form, or none of them.
    if any(first and second and list(first) != list(second)
           for first, second in ((mine.lines, its.lines), (mine.entries, its.entries))):
        return False
    # Judged before anything is taken out: a save that both name, each in its own place.
    if any(save[part] != same[part] for save, same in ((mine.said(ref), its.said(ref)) for ref in mine.refs() & its.refs())
           for part in save.keys() & same.keys()):
        return False
    if any(unread):
        for side in both:
            side.leave_entries()
            side.rest = None
            if side.alone:
                side.unnamed = 0  # Without a notice only the block counts the saves.
    elif any(side.lines and not side.entries for side in both) and (mine.entries or its.entries):
        return False  # A form without the names has them in neither place.
    if not (mine.lines and its.lines):
        for side in both:
            side.leave_lines()
    if not (mine.entries and its.entries):
        for side in both:
            side.leave_entries()
    for parts in (_REASONS, _STEPS):
        if not (mine.gives(parts) and its.gives(parts)):
            for side in both:
                side.leave(parts)
    if mine.counts is None or its.counts is None:
        for side in both:
            side.counts, side.unnamed = None, 0
    return None if mine == its else False


#: Stands for what a process could not read of its caller's saves.
_UNTOLD = object()


def _in_short(notice: str | None, block: Any) -> bool:
    """Whether a reply tells of its caller's saves in `SHORT`."""
    return (write_intake_notice.read_short_line(notice) is not None or _cut_sentence(notice, block)
            or isinstance(block, Mapping) and "state" not in block)


def _cut_sentence(notice: str | None, block: Any) -> bool:
    """Whether the reply counts saves in `SHORT`'s sentence for those that are not all past their window."""
    return write_intake_notice.is_cut_line(notice) or isinstance(block, Mapping) and write_intake_notice.is_cut_line(
        block.get("summary"))


def _old_failures(notice: str | None, block: Any) -> tuple[Any, Any] | None:
    """What a reply tells of failures past their naming window, in `SHORT` or in whole words: the number and the review's
    call of its notice, and the numbers of its block. None for a reply that tells of any other save, too."""
    counted: Any = None
    if notice == write_intake_notice.UNKNOWN_LINE:
        counted = _UNTOLD
    elif notice:
        counted = write_intake_notice.read_short_line(notice) or (
            None if "\n" in notice else write_intake_notice.read_past_line(notice))
        if counted is None:
            return None
    if block is None or block == _UNREAD:
        return counted, _UNTOLD if block else None
    if not isinstance(block, Mapping):
        return None
    diagnostics, summary = block.get("diagnostics", {}), block.get("summary")
    own = block.get("failed", 0) + block.get("kept", 0)
    said = write_intake_notice.read_short_line(summary) or write_intake_notice.read_past_line(summary)
    if block.get("saves") or block.get("queued") or "unmatched_failed" in diagnostics or (
            said[0] != own if said else summary is not None or own and "state" in block):
        return None
    return counted, (block.get("failed", 0), block.get("kept", 0), diagnostics.get("other_logins_failed", 0),
                     block.get("coverage"), block.get("older_saves"))


def without_saves(one: Mapping[str, Any], other: Mapping[str, Any]) -> tuple[Any, Any] | None:
    """The `user_summary` of two replies without what each tells there of its own saves; None when that part of one of them
    cannot be cut out for certain.

    The part is made once more from what the reply says of its saves in `unsettled_writes` and `save_notice`, and only
    exactly those words are taken out. Whatever else stands before or after them stays.
    """
    bare, had = [], []
    for reply in (one, other):
        said, part = reply.get("user_summary"), _spoken(reply)
        if part is None:
            return None
        if not (part and said and isinstance(said, str)):
            bare.append(said)
            had.append(False)
            continue
        before, found, after = said.rpartition(f". {part}")
        if not found:
            return None
        bare.append(before + after)
        had.append(True)
    if had[0] != had[1]:
        # The words before the part take a full stop for it, so nobody can say whether they had one of their own.
        bare = [said.removesuffix(".") if isinstance(said, str) and not cut else said
                for said, cut in zip(bare, had, strict=True)]
    return bare[0], bare[1]


#: How the summary of a block counts the saves that are not confirmed, those that a later save replaced, and the old ones.
_COUNTED = (re.compile(r"(\d+) (?:saves? from earlier|earlier saves? needs? attention)"),
            re.compile(r"(\d+) earlier saves? failed, and a later save"), re.compile(r"(\d+) earlier saves? failed; "))


def _spoken(reply: Mapping[str, Any]) -> str | None:
    """What `render_unsettled_writes` added to the `user_summary` of this reply, "" for nothing; None when its block does
    not tell that for certain. The block counts the kept saves, and the summary leaves them out (`recall_spoken`)."""
    block = reply.get("unsettled_writes")
    if block is None:
        return ""
    if block == _UNREAD:
        return ""
    if "state" not in block:
        return ""  # `SHORT` says nothing to the person.
    summary = block.get("summary", "")
    own, later, past = (int(found[1]) if (found := counted.search(summary)) else 0 for counted in _COUNTED)
    # The block counts the old saves with the others, and its summary counts them apart.
    kept = sum(block.get(count, 0) for count in ("failed", "queued", "kept")) - own - later - past
    notice = write_intake_notice.read_recall_lines(reply.get(write_intake_notice.NOTICE_KEY))
    lines = {} if notice is None else notice.saves
    names, kept_names, later_names = [], [], []
    for save in block.get("saves", ()):
        name = save.get("title") or lines.get(save["ref"], {}).get("title") or f"untitled ({save.get('command')})"
        if save.get("state") == write_intake_kept.KEPT:
            kept_names.append(name)
        elif not (later and save.get("later_save")):
            names.append(name)
        if save.get("later_save"):
            later_names.append(name)
    say = partial(write_intake._unsettled_sentence, own=own, later=later, kept=kept, for_person=True)  # noqa: SLF001
    named = {"names": names, "kept_names": kept_names, "later_names": later_names}
    route = write_intake.review_route()
    for cloud in (False, True):
        # The summary of a compact recall's block only counts the saves; that of a whole one names them, too.
        for listed in ({"names": ()}, named):
            # Each surface spells the review's call for itself, so the block says how this one does.
            begins = re.escape(say(**listed, cloud=cloud)).replace(re.escape(route), "(.+?)", 1)
            if found := re.match(begins.replace(re.escape(route), r"\1"), summary):
                told = say(**{**named, "kept_names": ()}, kept=0, cloud=cloud)
                return told.replace(route, found[1] if found.re.groups else route)
    return None


#: What a form without the refusals leaves out of what it says of a save, and what one without the steps does.
_REASONS = ("refusal", "refused")  # nosemgrep: ep-word-set -- the closed field names of `_entry` and `read_recall_lines`
_STEPS = ("step", "redeem", "fill", "resend", "next_step", write_intake_kept.OVERRIDES_NOT_KEPT)  # nosemgrep: ep-word-set -- the same
#: How the block's summary says that no part of the reply names a save.
_NOT_NAMED = re.compile(r" ?This reply does not name (\d+) of these\.")


@dataclass(slots=True)
class _Told:
    """What one compact recall tells of its caller's saves, apart, so that `agree` can take a part out of it."""

    #: The lines that the notice has in every form; None when its process could not count the saves.
    counts: tuple[str, ...] | None
    #: Whether the notice says that the review tells how to clear a save.
    clears: bool
    #: How many saves the reply says that it does not name. Without a notice the block says it, and counts the queued ones.
    unnamed: int
    alone: bool = field(compare=False)
    #: What the lines of the notice and the entries of the block say of each save, by its reference.
    lines: dict[str, dict[str, Any]]
    entries: dict[str, dict[str, Any]]
    #: The block without its entries.
    rest: dict[str, Any] | None

    @classmethod
    def read(cls, notice: str | None, block: Any) -> _Told | None:
        """The notice and the block of a reply, read back; None when one of them has a form that no reply has."""
        uncounted = notice == write_intake_notice.UNKNOWN_LINE
        said = write_intake_notice.read_recall_lines(None if uncounted else notice)
        if said is None or not (block is None or isinstance(block, Mapping)):
            return None
        rest = None if block is None else {key: value for key, value in block.items() if key != "saves"}
        unnamed, entries, step = said.unnamed, {}, None
        if rest and "next_step" in rest:
            shared = rest.pop("next_step")
            step = next((which for which in (True, False) if shared == _each_step(which)), None)
            if step is None:
                return None
        if rest and (more := _NOT_NAMED.search(rest.get("summary", ""))):
            rest["summary"], unnamed = _NOT_NAMED.sub("", rest["summary"]), unnamed + int(more[1])
        for save in (block or {}).get("saves", ()):
            entry = {key: value for key, value in save.items() if key != "ref"}
            if save["ref"] in entries:
                return None
            if save["ref"] not in said.saves:
                entry = {"title": None, **entry, "outcome": _outcome(entry)}
                if step is not None and entry.get("committed", False) is None:
                    entry["next_step"] = write_intake_settle.unknown_step(entry["title"], read_first=step)
            elif entry.keys() & {"title", "outcome", "refusal", *(("next_step",) if "committed" in entry else ())}:
                return None  # The line in the notice says that.
            entries[save["ref"]] = entry
        return cls(None if uncounted else said.counts, said.clears, unnamed, notice is None, said.saves, entries, rest)

    def refs(self) -> set[str]:
        return self.lines.keys() | self.entries.keys()

    def said(self, ref: str) -> dict[str, Any]:
        """What the reply says of one save, in either place."""
        return {**self.entries.get(ref, {}), **self.lines.get(ref, {})}

    def _leave(self, refs: set[str]) -> None:
        """Count these saves as ones that the reply does not name. The count of a notice holds no queued save."""
        self.unnamed += sum(self.alone or self.said(ref).get("state") not in write_intake._OPEN_STATES for ref in refs)  # noqa: SLF001

    def leave_lines(self) -> None:
        """As a process without the time for the names tells it: the block says what it can of the saves that it lists."""
        self._leave(self.lines.keys() - self.entries.keys())
        self.entries = {ref: {part: value for part, value in self.said(ref).items() if part not in ("step", "refused")}
                        for ref in self.entries}
        self.lines, self.clears = {}, False

    def leave_entries(self) -> None:
        """As a form without names tells it: the block lists no save."""
        self._leave(self.entries.keys() - self.lines.keys())
        if self.entries and self.rest is not None:
            self.rest["truncated"] = True
        self.entries = {}

    def gives(self, parts: tuple[str, ...]) -> bool:
        return any(part in save for save in (*self.lines.values(), *self.entries.values()) for part in parts)

    def leave(self, parts: tuple[str, ...]) -> None:
        """As a form without these parts tells it."""
        for told in (self.lines, self.entries):
            for ref, save in told.items():
                told[ref] = {part: value for part, value in save.items() if part not in parts}
        if parts is _STEPS and self.rest is not None:
            self.rest.pop("redeem_call", None)


def _outcome(entry: Mapping[str, Any]) -> str | None:
    """The outcome that the notice would give a save which only the block names; None for one still in the queue."""
    if (said := entry.get("outcome")) is not None:
        return write_intake_notice.SAVED_FOLLOW_UP_FAILED if said == _LANDED else said
    if entry.get("state") in write_intake._OPEN_STATES:  # noqa: SLF001
        return None
    return write_intake_notice.NOT_CONFIRMED if entry.get("committed", False) is None else write_intake_notice.NOT_SAVED


def _without(released: dict[str, Any], block: Mapping[str, Any] | None) -> dict[str, Any]:
    """`released` as it was before `render_unsettled_writes` put `block` and its words in it."""
    if "unsettled_writes" not in released:
        return released
    bare = {key: value for key, value in released.items() if key != "unsettled_writes"}
    spoken = (block or {}).get(write_intake._SPOKEN, (block or {}).get("summary"))  # noqa: SLF001
    said = bare.get("user_summary")
    if spoken and isinstance(said, str) and said.endswith(f" {spoken}"):
        said = said.removesuffix(f" {spoken}")
        # The words before it end with the vault's name, which takes a full stop only before another sentence.
        mark = serving_vault.summary_suffix(mark_read_only=True)
        bare["user_summary"] = said.removesuffix(".") if said.endswith(f"{mark}.") else said
    return bare


def _numbers(block: Mapping[str, Any], *, alone: bool) -> dict[str, Any]:
    """The `unsettled_writes` block in `SHORT`: its numbers that are not zero, and the sentence when the reply has no
    `save_notice`. They are for the operator and for the comparison of two processes. An unknown block stays as it is."""
    facts = block.get(write_intake._FACTS)  # noqa: SLF001
    if facts is None:
        return block
    others = {name: number for name, number in block.get("diagnostics", {}).items()
              if name in ("other_logins_failed", "unmatched_failed")}
    said = None
    if alone:
        own = block.get("failed", 0) + block.get("kept", 0)
        unconfirmed, landed = min(facts.unconfirmed, own), len(facts.landed)
        failed, queued = max(own - unconfirmed - landed, 0), block.get("queued", 0)
        if not (block.get("saves") or queued):
            said = write_intake_notice.short_line(facts.past) if facts.past else None
        elif failed or unconfirmed or landed or queued:
            said = write_intake_notice.short_line(
                failed, unconfirmed, queued, landed=landed, past=False, windowed=facts.retired)
    return {
        **({"summary": said} if said else {}),
        write_intake._SPOKEN: "",  # noqa: SLF001
        **{number: block[number] for number in ("failed", "queued", "kept") if block.get(number)},
        **({"diagnostics": others} if others else {}),
        **{mark: block[mark] for mark in ("coverage", "older_saves") if mark in block},
    }


def _each_step(read_first: bool) -> str:
    """The settle step that a block gives once. Its list can hold saves of every kind, so it says for which ones it is."""
    step = write_intake_settle.unknown_step(None, read_first=read_first)
    return f"For each save here with `committed: null`, one by one: {step}"


def _worded(block: dict[str, Any], level: int, *, named: frozenset[str], alone: bool) -> dict[str, Any]:
    """The `unsettled_writes` block in this form; an unknown one stays as it is.

    `named` holds the saves that the reply's `save_notice` names, and `alone` says that the reply has none.
    """
    facts = block.get(write_intake._FACTS)  # noqa: SLF001
    if facts is None:
        return block
    saves = [_entry(save, facts, level, named=save["ref"] in named) for save in block["saves"]] if level < NO_NAMES else []
    alike = [save["ref"] for save in saves if save.get("redeem") == write_intake_kept.redeem_call(save["ref"])]
    once = len(alike) > 1
    if once:
        saves = [{**save, "redeem": write_intake_kept.redeem_name()} if save["ref"] in alike else save for save in saves]
    stepped = [save["ref"] for save in saves if save.get("committed", False) is None and "next_step" in save]
    # A save that the notice names counts too: the step would be read as its own.
    steps = {save["ref"] in facts.read_first for save in saves if save.get("committed", False) is None}
    step = _each_step(*steps) if len(stepped) > 1 and len(steps) == 1 else None
    if step:
        saves = [{key: value for key, value in save.items() if key != "next_step"} if save["ref"] in stepped else save
                 for save in saves]
    say = partial(write_intake._unsettled_sentence, **facts.wording)  # noqa: SLF001
    # Each title stands beside its reference, so the summary only counts.
    counted = partial(say, names=(), kept_names=(), later_names=())
    summary = counted(past=facts.past, unnamed=max(0, facts.current - len(saves)) if alone else 0)
    route = write_intake.review_route()
    if facts.cloud and facts.current:
        summary += f" Check a save that is not confirmed with {route} before you call it saved."
    if facts.offers:
        summary += f" {'That review' if route in summary else route} tells how to clear a save."
    if facts.retired and summary:
        summary += f" {write_intake_notice.OLDER_IN_REVIEW}"
    return {
        **{key: value for key, value in block.items() if key != "summary"},
        **({"summary": summary.strip()} if summary else {}),
        write_intake._SPOKEN: write_intake.recall_spoken(  # noqa: SLF001
            facts.wording if level < NO_NAMES else {**facts.wording, "names": (), "later_names": ()}),
        **({"redeem_call": write_intake_kept.redeem_call(ANY_REF)} if once else {}),
        **({"next_step": step} if step else {}),
        "saves": saves,
        "truncated": block["truncated"] or len(saves) < len(block["saves"]),
    }


def _entry(save: Mapping[str, Any], facts: write_intake.UnsettledFacts, level: int, *, named: bool) -> dict[str, Any]:
    """One save of the block: its title, refusal and settle step stand here only when the notice does not name it."""
    entry = dict(save)
    if named:
        entry.pop("title", None)
        if "committed" in entry:
            entry.pop("next_step", None)
    else:
        if save["ref"] in facts.landed:
            entry["outcome"] = _LANDED
        if level < NO_REFUSALS and save["ref"] in facts.refusals:
            entry["refusal"] = facts.refusals[save["ref"]]
    if level >= NO_STEPS:
        for key in ("redeem", "fill", "resend", "next_step", write_intake_kept.OVERRIDES_NOT_KEPT):
            entry.pop(key, None)
    return entry
