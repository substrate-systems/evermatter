"""The save notice for owner replies from the serving process.

The notice counts the unresolved saves of the caller's client registration in two groups: failed
saves (failed rows whose outcome is known, and kept rows past their grace) and saves not confirmed
(outcome-unknown rows). It adds a line while the caller's scope or the cell is at a kept cap.

Where the caller's current access shows stored save details, the notice also names up to five of
those saves, newest first, with the reason each one ended and how it clears. A caller that cannot
see stored details gets the counts alone, so the counts need no disclosure check. The notice records
no delivery. A failed save is named for `naming_window_seconds()` after it failed (a kept save, after its grace)
and on the reply to a call that resends or settles it; after that the notice counts it and names the review that
lists it, which only changes what a reply says: the save stays counted until it is dismissed, settled or redeemed,
or until its own call lands, or until `RETIRE_SECONDS` after it failed, when the notice stops counting it and
its row stays. The `unsettled_writes` block of save and recall replies reads the same `retirement`, so both
apply the same window and leave out the same saves. A later applied save to the same target supersedes a kept row, but only marks a
queued failure, which stays named until its own call lands. Error codes and references stay in a
marked diagnostics line.

The counts come from count rows that the intake's own triggers keep in the same transaction as
each change, whichever process makes it: the receipt counts, the kept totals and the
outcome-unknown counts. So the serving process records no transition itself and never recounts
rows. Each count is one range aggregate over the caller's client registration, however many scopes
it holds. The process caches each caller's counts with the grace deadlines of its kept rows, and reads
them again after `PRAGMA data_version` shows a commit, when a cached save reaches its retirement mark, or soon after a read dropped its names. A kept row joins the failed group when its
grace ends with no store read. A read is a few aggregates, one read of the kept rows still in their
grace (which the kept caps bound) and the names, under a time bound. A read whose names do not
finish inside the bound keeps its counts and goes without names.

One background thread for each vault refreshes the counts on its own connection: it checks
`PRAGMA data_version` and reads when a commit shows. A reply asks for a refresh that starts after it
asked, and waits a short time for it. A reply whose refresh has not finished answers from the last
counts: a recent notice of something to review stands, and anything else is unknown, because only a
fresh read can show that nothing failed. The refresh has a longer bound of its own, so a read that a busy
service slows still reaches the cache and the next reply.
"""

from __future__ import annotations

import contextvars
import logging
import math
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

NOTICE_KEY = "save_notice"
FULL_LINE = "Kept saves are full; review them to keep new ones."
UNKNOWN_LINE = "Evermatter could not check for failed saves; see review."
#: A reply waits at most this long to ask for a refresh, then uses the last counts.
_LOCK_SECONDS = 0.01
#: A reply waits at most this long for its refresh, then uses the last counts.
_READ_SECONDS = 0.05
#: The bound of one refresh (connect, version check and read): past it the refresh fails and the last counts stand.
#: It is longer than a reply's wait because CPU-bound threads of a busy service slow a connect and read past that
#: wait, and a refresh cut at the reply's wait would fail on every reply.
_REFRESH_SECONDS = 2.0
#: A failed read is tried again after 1 s, doubling to 30 s. The last counts stand for 60 s after
#: the first failure; then the counts are unknown until a read succeeds.
_RETRY_FIRST_SECONDS, _RETRY_MOST_SECONDS, _UNKNOWN_AFTER_SECONDS = 1.0, 30.0, 60.0
#: Callers whose counts one process keeps; past it the cache starts again.
_CACHED_CALLERS = 1024
#: A notice names at most this many saves; its counts still cover every one.
NAMED_LIMIT = 5
#: A failed or kept save stops being announced this long after it failed. Only the announcement ends: its row, its
#: kept input and its review entry stay until the save lands, a later save supersedes it or the owner dismisses it.
#: A save whose outcome is unknown is never retired: it may be unsaved, and its line is how the person learns to check.
RETIRE_SECONDS = 7 * 24 * 3600.0
#: What a reply that leaves retired saves out of its own list of saves says about them.
OLDER_IN_REVIEW = "Older failed saves are left out of this list; they stay in review."
#: How long after a failure a reply names the save in full: a queued save usually fails within seconds of its answer,
#: while the conversation that sent it is still active. After it, a reply counts the save and names the review that
#: lists it, so a failure whose sender went idle is not named, hours later, to an unrelated conversation. A product
#: default, not an owner setting: no owner choice depends on it. The environment variable lets the outcome runner
#: shorten it; it never reaches past `RETIRE_SECONDS`.
NAMING_WINDOW_ENV = "EVERMATTER_SAVE_NAMING_WINDOW_SECONDS"
_NAMING_WINDOW_SECONDS = 15 * 60.0
#: A read looks for names in this many scopes of the registration: the ones that hold its newest saves.
_NAMED_SCOPES = 8
#: A read ranks this many scopes of the registration, besides the caller's own, by their newest save; each costs up
#: to two seeks, one for each state it holds. A save in a scope past them is counted, never named.
_CANDIDATE_SCOPES = 64
#: A read whose names did not finish tries them again after this long, so one slow read does not hide them
#: until the next commit.
_NAMES_RETRY_SECONDS = 5.0
#: The longest refusal message or held candidate that the notice quotes. A remediation is quoted whole.
_REASON_CHARS = 240
#: The longest remediation that the notice quotes. A longer one is not quoted at all: the notice rides on every reply,
#: and a cut one would hand the agent half an instruction. Shared remediations stay well under it; one that embeds
#: registry values can grow with the vault.
_REMEDIATION_CHARS = 600


#: A stored refusal's words, as SQL columns that follow others. A row with no valid error gives none.
REFUSAL_COLUMNS = "".join(
    f", CASE WHEN json_valid(intake.error) THEN json_extract(intake.error, '$.{field}') END AS {field}"
    for field in ("message", "remediation"))


def naming_window_seconds() -> float:
    """How long after a save failed (or, for a kept save, after its grace ended) a reply still names it."""
    try:
        window = float(os.environ.get(NAMING_WINDOW_ENV, _NAMING_WINDOW_SECONDS))
    except ValueError:
        return _NAMING_WINDOW_SECONDS
    if not math.isfinite(window):
        return _NAMING_WINDOW_SECONDS
    return min(max(0.0, window), RETIRE_SECONDS)


#: How a named save ended. They are this module's own labels for the three ways a failed row reads.
NOT_SAVED, NOT_CONFIRMED, SAVED_FOLLOW_UP_FAILED = "not_saved", "not_confirmed", "saved_follow_up_failed"


@dataclass(frozen=True, slots=True)
class Named:
    """One failed save as the notice names it: what it was, and why it ended."""

    ref: str
    seq: int
    outcome: str
    #: The internal command. A reply names the tool that its own surface lists for it, because the read is cached for
    #: every surface and runs off the reply.
    command: str
    #: The save's title, or the note or collection it targets; None for a save that named neither.
    label: str | None
    code: str | None
    message: str | None
    remediation: str | None
    #: The held candidate that a refused Records save left in its collection; None when it left none.
    held: str | None
    #: When a kept save was told to its sender; the notice names it once its grace has ended.
    told_at: float | None
    #: True for a queued save, which holds no input: the review dismisses it but cannot settle or redeem it.
    queued: bool = False
    #: A later save of its target answered this failure: the resend step no longer applies to it.
    later: bool = False
    #: An unknown save whose target may have changed after it, read from the stored mark: its line asks the person.
    #: A row that an earlier release left is unmarked and counts as read-first until the sweep classifies it.
    read_first: bool = True
    #: When the save failed, as the stored row records it; None when the row records no time.
    failed_at: float | None = None
    #: Whether its commit boundary permits a shared dismissal.
    can_gather: bool = True
    #: When its naming window started: its failure, or for a kept save the end of its grace; None when unread.
    started_at: float | None = None

    def retired(self, now: float) -> bool:
        """Whether the save failed long enough ago that the notice stops announcing it."""
        return (self.outcome != NOT_CONFIRMED and self.failed_at is not None
                and self.failed_at < now - RETIRE_SECONDS)

    def past_window(self, now: float, window: float) -> bool:
        """Whether the save's naming window has ended: a reply counts it instead. A save not confirmed has none."""
        return (self.outcome != NOT_CONFIRMED and self.started_at is not None
                and self.started_at < now - window)


@dataclass(frozen=True, slots=True)
class Counts:
    failed: int = 0
    unconfirmed: int = 0
    full: bool = False
    unknown: bool = False
    named: tuple[Named, ...] = ()
    #: True when the failed count leaves out saves that `RETIRE_SECONDS` retired: the line says so.
    windowed: bool = False
    #: Counted failed saves whose naming window has ended: no line names them, and the count line names the review.
    past_window: int = 0
    #: Whether one of those can be dismissed together with others (`shared_dismissal_allowed`).
    gather_past: bool = False


@dataclass(frozen=True, slots=True)
class Aged:
    """The saves of one retiring scope past an age: those over `RETIRE_SECONDS` that no reply announces, and those
    still counted whose naming window has ended, which no reply names."""

    #: Failed saves whose outcome is known.
    failed: int = 0
    #: Those of the failed saves that a later save of their target answered (`write_intake_kept.LATER_COUNTS`).
    later: int = 0
    #: Open kept saves.
    kept: int = 0
    #: The same three for saves that `RETIRE_SECONDS` has not retired but whose naming window has ended.
    past_failed: int = 0
    past_later: int = 0
    past_kept: int = 0
    #: Whether one of those can be dismissed together with others (`shared_dismissal_allowed`), and whether one of the
    #: retired ones can.
    gather: bool = False
    gather_retired: bool = False


@dataclass(frozen=True, slots=True)
class Retirement:
    """Which failed and kept saves of one client registration no reply announces: the notice's and `unsettled_writes`'.

    A save retires `RETIRE_SECONDS` after it failed, unless its outcome is unknown. After its naming window a save is
    counted and no longer named; a save whose outcome is unknown has no window. The rule holds for the whole
    registration or not at all: when a bounded read cannot reach every save, `scopes` is empty and every save is
    announced and named, whatever its age.
    """

    #: A save that failed before this time retires.
    cutoff: float
    #: The scopes that retire, each with its retired saves: every scope of the registration that holds a save, or none.
    scopes: Mapping[str, Aged]
    #: When the oldest save still announced passes `RETIRE_SECONDS`; None when none will.
    retire_at: float | None = None
    #: A save whose window started before this time is past it, and the window's length.
    named_cutoff: float = 0.0
    window: float = 0.0
    #: When the oldest save still named passes its naming window; None when none will.
    window_edge: float | None = None
    #: Whether the store holds the kept columns that a kept save's window starts from.
    kept_columns: bool = True

    @classmethod
    def none(cls, now: float) -> Retirement:
        """The decision that retires and windows nothing."""
        window = naming_window_seconds()
        return cls(now - RETIRE_SECONDS, {}, named_cutoff=now - window, window=window)

    @property
    def retired(self) -> int:
        """The failed and kept saves that retire, across the registration."""
        return sum(aged.failed + aged.kept for aged in self.scopes.values())

    @property
    def past_window(self) -> int:
        """The failed and kept saves that are still counted but past their naming window, across the registration."""
        return sum(aged.past_failed + aged.past_kept for aged in self.scopes.values())

    @property
    def gather_past(self) -> bool:
        return any(aged.gather for aged in self.scopes.values())

    def named(self, scope: str) -> tuple[str, tuple[float, ...]]:
        """The condition of `announced`, narrowed to the saves a reply still names in full.

        A save that is not confirmed has no window, so it stays named for as long as it is announced.
        """
        if scope not in self.scopes:
            return "", ()
        from . import write_intake_access

        return (f" AND (({_started(self.kept_columns)} >= ? AND {_FAILED_AT} >= ?) OR {write_intake_access.unresolved_effect_sql('intake')})",
                (self.named_cutoff, self.cutoff))

    def announced(self, scope: str) -> tuple[str, tuple[float, ...]]:
        """A condition on the `intake` rows of `scope`, with its parameters, that keeps the saves a reply announces.

        It starts with " AND " for a query to append to its WHERE clause, and is empty for a scope that retires
        nothing. A query that applies it before its LIMIT reads recent saves that older ones would push out.
        """
        if scope not in self.scopes:
            return "", ()
        from . import write_intake_access

        # Only a failed row can be unresolved, so a kept row stays exactly while it is recent.
        return (f" AND ({_FAILED_AT} >= ? OR {write_intake_access.unresolved_effect_sql('intake')})",
                (self.cutoff,))


def _clip(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= _REASON_CHARS else text[:_REASON_CHARS].rstrip() + "..."


def refusal_text(message: str | None, remediation: str | None) -> str:
    """Why a save was refused, in one field: the refusal's words, then what to do where that can be quoted whole."""
    fix = " ".join((remediation or "").split())
    return _sentences(_clip(message), fix if len(fix) <= _REMEDIATION_CHARS else "")


def _sentences(*said: str) -> str:
    return _joined(*(part if part.endswith((".", "!", "?")) else f"{part}." for part in said if part))


def _named_line(save: Named, *, refusal: bool = True, step: bool = True, offer: bool = True,
                below: bool = True) -> str:
    """One named save's line: the first sentence is for the person; the rest is for the agent.

    The agent-facing part may name a tool. No error code or raw refusal text appears. When a later
    save wrote the target, the line carries the read-and-check step instead of "correct it and send it again".
    A compact recall leaves out the `offer` to dismiss, and the `refusal` and the `step` where they have no room.
    `below` says that the refusal's words stand in the notice's last line, not in this one.
    """
    from .write_intake import _KEPT_CHECK, INCOMPLETE_SAVE
    from .write_intake_settle import DISMISSAL_OFFER, named

    what = named(save.label) if save.label else "a save with no title"
    dismissal = DISMISSAL_OFFER if offer else ""
    compare = _KEPT_CHECK if step and not save.queued else ""
    if save.outcome == NOT_CONFIRMED:
        # Queued and kept alike: the agent settles it, or sends it again, or asks the person (decision 7).
        return _joined(f"Not confirmed: {what}. It may have landed.",
                       _settle(save.label, read_first=save.read_first, queued=save.queued) if step else "")
    if save.outcome == SAVED_FOLLOW_UP_FAILED:
        return _joined(f"Saved, but its follow-up failed: {what}.", dismissal)
    # A refusal's own message names its tool and fields, so it goes to the diagnostics line. The remediation is
    # written to be read as it stands; a refusal that has none is told as refused, with its words in the diagnostics.
    # Quoted as written, so the agent never acts on half an instruction; only its line breaks fold into the line.
    reason = " ".join((save.remediation or "").split())
    if not reason or len(reason) > _REMEDIATION_CHARS:
        reason = "Evermatter refused it; the diagnostics line below has its words." if below else _NO_REASON
    if not save.queued:
        fix = compare
    elif save.code == INCOMPLETE_SAVE:
        fix = ""
    elif save.later:
        # A later save of the same target already answered this failure, so correcting and sending it
        # again writes twice: the line carries the unsettled block's own next step instead.
        from . import write_intake

        fix = f"A later save wrote the same target. {write_intake._later_save_next_step(1)}"  # noqa: SLF001
    elif save.held:
        # Sending the same value again is refused again: the held candidate is the way to correct and keep it.
        fix = _HELD.format(held=_clip(save.held))
    else:
        fix = "Correct it and send it again."
    # A registration's every conversation reads this line, so its first sentence tells the person a fact
    # about an earlier save, which may not be this conversation's.
    return _joined(f"Earlier, {what} was not saved.", reason if refusal else "", fix if step else "", dismissal)


def _named_lines(named: Sequence[Named]) -> list[str]:
    """The lines of the named saves. Unconfirmed saves with the same step share one line, so a reply gives it once."""
    shared: dict[tuple[bool, bool], list[Named]] = {}
    for save in named:
        if save.outcome == NOT_CONFIRMED:
            shared.setdefault((save.read_first, save.queued), []).append(save)
    found = []
    for save in named:
        group = shared[save.read_first, save.queued] if save.outcome == NOT_CONFIRMED else [save]
        if len(group) == 1:
            found.append(_named_line(save))
        elif save is group[0]:
            found.append(_unconfirmed_line(group))
    return found


def _unconfirmed_line(saves: Sequence[Named]) -> str:
    """One line for several saves of the same step, by title: files of one send often share theirs."""
    from .write_intake import _KEPT_CHECK
    from .write_intake_settle import named, unknown_step

    titles = []
    for label, count in Counter(save.label for save in saves).items():
        titled = named(label) if label else "with no title"
        titles.append(f"{count} saves {'titled ' if label else ''}{titled}" if count > 1
                      else titled if label else "a save with no title")
    return _joined(f"Not confirmed: {', '.join(titles)}. Each may have landed.",
                   "" if saves[0].queued else _KEPT_CHECK,
                   f"For each one: {unknown_step(None, read_first=saves[0].read_first)}")


#: The reason in a compact recall's line when the refusal gave none that can be quoted whole.
_NO_REASON = "Evermatter refused it."


def _joined(*sentences: str) -> str:
    return " ".join(sentence for sentence in sentences if sentence)


#: What a line says of a refused Records save whose candidate the collection kept: the value to correct is named by
#: the refusal, and the held argument releases the candidate with the correction.
_HELD = "The refused row is kept as a held candidate: send it again with held={held} and the corrected value."


#: What follows the count in the notice and in a recall reply when every counted save is past its window: without it,
#: agents told the person about another conversation's failure in answers to unrelated questions. It still has the
#: person told, beside a save of theirs, so a conversation that only answers questions never brings it up. It reads
#: the same for one save and for several.
PAST_IS_NOT_NEWS = (
    "This may come from another conversation. Leave it out of an answer about something else. Tell the person in one "
    "line after you save something for them, or when they ask about their saves.")


def _groups(counts: Counts) -> str:
    """The counted saves of the notice's first line; empty when nothing is unresolved."""
    groups = []
    if counts.failed:
        recent = " in the last 7 days" if counts.windowed else ""
        groups.append(f"1 save failed{recent}" if counts.failed == 1 else f"{counts.failed} saves failed{recent}")
    if counts.unconfirmed:
        groups.append("1 save not confirmed" if counts.unconfirmed == 1
                      else f"{counts.unconfirmed} saves not confirmed")
    return ", ".join(groups)


#: What the closing line of a notice tells the person of the saves that it names.
_FAILED, _FAILED_WHY = "what failed", "what failed and why"


def _telling(what: str, outcomes: Sequence[str]) -> str:
    """Who tells the person about the named saves. A recent save is named to every conversation of the registration,
    also to one that never sent it, whose answer would otherwise report a save that its sender has long corrected.
    A save that is not confirmed needs the person's check, so any conversation tells of it. When both kinds are named,
    each part says which saves it is about."""
    unconfirmed = [outcome == NOT_CONFIRMED for outcome in outcomes]
    if all(unconfirmed):
        return f"Tell the person {what}."
    if any(unconfirmed):
        return (f"Tell the person which save is not confirmed. If you sent the one that was not saved, tell the person "
                f"{what}. Otherwise leave that one out of an answer about something else.")
    return f"If you sent it, tell the person {what}. Otherwise leave it out of an answer about something else."


def only_past(counts: Counts) -> bool:
    """Whether every save that the notice counts is past its naming window."""
    return 0 < counts.failed <= counts.past_window and not counts.unconfirmed and not counts.named


def lines(counts: Counts) -> list[str]:
    """The notice's lines for `counts`; none when nothing is unresolved and no cap is full."""
    if counts.unknown:
        return [UNKNOWN_LINE]
    groups = _groups(counts)
    from .write_intake_settle import DISMISSAL_GATHER

    found = []
    if groups and counts.past_window:
        # A save past its window is counted, never named: no title, reference or diagnostics. The line names the
        # review that lists it and, when one can be dismissed together, the offer to do so. Its reader is any
        # conversation of the registration, so when nothing newer is counted it also says when to tell the person.
        found.append(f"{groups}; {_review_route()} lists them." + (
            f" {PAST_IS_NOT_NEWS}" if only_past(counts) else "") + (
            f" {DISMISSAL_GATHER}" if counts.gather_past else ""))
    elif groups:
        found.append(f"{groups}; see review.")
    if counts.named:
        found += _named_lines(counts.named)
        if (any(save.outcome != NOT_CONFIRMED and save.can_gather for save in counts.named)
                and not (counts.past_window and counts.gather_past)):
            found.append(DISMISSAL_GATHER)
        more = counts.failed + counts.unconfirmed - counts.past_window - len(counts.named)
        if more > 0:
            found.append(f"And {more} more; see review.")
        found.append(_telling(_FAILED_WHY, [save.outcome for save in counts.named]))
        # Codes and references are for the agent's tools and the person's review; they are not the answer.
        found.append("Diagnostics: " + "; ".join(_all_diagnostics(counts.named)))
    return [*found, FULL_LINE] if counts.full else found


#: What the count line of a recall says of the review that it names, where a save can be cleared.
_CLEARS = " and tells how to clear a save"


#: What a cut sentence on saves asks for, by what it counts.
_LOOK = "Tell the person, and check before calling one saved or sending it again"
_LOOK_MIXED = ("Tell of the unconfirmed, and check before calling one saved or sending it again; "
               "of the others only if this chat sent them, or if asked")
_ASKED = "Tell only if this chat sent it, or if asked"


def short_line(failed: int, unconfirmed: int = 0, queued: int = 0, *, landed: int = 0, past: bool = True,
               windowed: bool = False) -> str:
    """The one sentence on earlier saves in a recall that was cut.

    With `past`, every save that it counts is past its naming window, and it says in fewer words what the count line and
    `PAST_IS_NOT_NEWS` say. Otherwise it counts apart the unconfirmed, the failed, those that `landed` with a failed
    follow-up and the queued, and it says "in 7 days" only of a count that leaves out what is older (`windowed`). Only a
    save that is not confirmed is every chat's to tell of.
    """
    if past and not (unconfirmed or queued or landed):
        return (f"{failed} {'save' if failed == 1 else 'saves'} failed in 7 days, maybe in another chat. "
                f"Tell only beside a save or if asked: {_review_route()}")
    counted: list[str] = []
    for number, what in ((unconfirmed, "not confirmed"), (failed, "failed in 7 days" if windowed else "failed"),
                         (landed, "done but its follow-up failed"), (queued, "still queued")):
        if number:
            saves = "" if counted else f"{'save' if number == 1 else 'saves'} "
            counted.append(f"{number} {saves}{what}")
    if unconfirmed:
        then = _LOOK_MIXED if failed or landed else _LOOK
    else:
        then = _ASKED if failed or landed else "Details"
    return f"{', '.join(counted)}. {then}: {_review_route()}"


_SHORT_LINE = re.compile(
    r"(\d+) saves? failed in 7 days, maybe in another chat\. Tell only beside a save or if asked: (.+)")
_CUT_LINE = re.compile(
    r"\d+ saves? (?:not confirmed|failed|done but|still queued)[^\n]*?\. "
    rf"(?:{'|'.join(map(re.escape, (_LOOK, _LOOK_MIXED, _ASKED, 'Details')))}): [^\n]+")


def is_cut_line(said: str | None) -> bool:
    """Whether `said` is the sentence of a cut recall on saves that are not all past their window, with the line on a
    full cap or without it."""
    return bool(_CUT_LINE.fullmatch((said or "").removesuffix(f"\n{FULL_LINE}")))


#: The same in the whole words of a recall: the notice's line, and the beginning of the block's summary.
_PAST_LINE = re.compile(
    r"(\d+)(?: earlier)? saves? failed(?: in the last 7 days)?; (.+?) lists (?:it|them)"
    rf"(?:{_CLEARS})?\. {re.escape(PAST_IS_NOT_NEWS)}")


def read_short_line(said: str | None) -> tuple[int, str] | None:
    """The count and the review's call in `short_line`; None for any other text."""
    found = _SHORT_LINE.fullmatch(said or "")
    return found and (int(found[1]), found[2])


def read_past_line(said: str | None) -> tuple[int, str] | None:
    """The same from the whole words on failures past their naming window, when `said` begins with them alone."""
    found = _PAST_LINE.match(said or "")
    return found and (int(found[1]), found[2])


#: The parts of `recall_lines` that `read_recall_lines` looks for.
_CHECK_FIRST = "Check a save that is not confirmed in that review before you call it saved."
_NOT_NAMED = "This reply does not name {more} of them."
#: Every closing line of `_telling`, with whether the notice has room for the refusals.
_TELLINGS = {_telling(what, outcomes): what == _FAILED_WHY for what in (_FAILED, _FAILED_WHY)
             for outcomes in ((NOT_CONFIRMED,), (NOT_SAVED,), (NOT_SAVED, NOT_CONFIRMED))}


def _settle(title: str | None, *, read_first: bool, queued: bool) -> str:
    """The settle step of a save that is not confirmed. A kept one comes with the warning of a later save to its place."""
    from .write_intake import _KEPT_CHECK
    from .write_intake_settle import unknown_step

    return _joined("" if queued else _KEPT_CHECK, unknown_step(title, read_first=read_first))


def _step_first(count: int, *, read_first: bool, queued: bool) -> str:
    """The settle step before the lines of the `count` saves that share it. It says that each save takes the step for
    itself: an agent could otherwise check one target and send every save again."""
    whose = "For this save" if count == 1 else f"For each of these {count} saves, one by one"
    return f"{whose}: {_settle(None, read_first=read_first, queued=queued)}"


_STEP_FIRST = re.compile(r"For (?:this save|each of these (\d+) saves, one by one): .+")


def _by_step(named: Sequence[Named]) -> list[list[Named]]:
    """The named saves, those that are not confirmed together with the others that share their settle step. Each group
    stands where its first save stood, in every form alike."""
    groups: dict[tuple[bool, bool] | str, list[Named]] = {}
    for save in named:
        groups.setdefault((save.read_first, save.queued) if save.outcome == NOT_CONFIRMED else save.ref, []).append(save)
    return list(groups.values())


def recall_lines(counts: Counts, *, refusals: bool, steps: bool, names: bool, listed: frozenset[str]) -> list[str]:
    """The notice's lines in a compact recall. `refusals`, `steps` and `names` say what the reply has room for.

    The count line names the review, and says that it tells how to clear a save where `lines` offers the dismissal.
    Each save has one line that holds its title, its reference and why it was refused. Where several saves are not
    confirmed, their settle step stands once, before the lines of the saves that share it. `listed` holds the saves that
    the `unsettled_writes` block titles, so that the count of the unnamed ones is that of the whole reply.
    """
    if counts.unknown:
        return [UNKNOWN_LINE]
    found = []
    if groups := _groups(counts):
        offers = counts.past_window and counts.gather_past or any(
            save.outcome != NOT_CONFIRMED and save.can_gather for save in counts.named)
        found.append(f"{groups}; {_review_route()} lists them{_CLEARS if offers else ''}."
                     + (f" {PAST_IS_NOT_NEWS}" if only_past(counts) else ""))
    if counts.unconfirmed:
        found.append(_CHECK_FIRST)
    named = counts.named if names else ()
    several = sum(save.outcome == NOT_CONFIRMED for save in named) > 1
    for group in _by_step(named):
        once = several and group[0].outcome == NOT_CONFIRMED
        if once and steps:
            found.append(_step_first(len(group), read_first=group[0].read_first, queued=group[0].queued))
        found += [_joined(_named_line(save, refusal=refusals, step=steps and not once, offer=False, below=False),
                          f"Diagnostics: {_diagnostics(save, titled=False)}" if refusals else f"({save.ref})") for save in group]
    told = {save.ref for save in named} | listed
    if (more := counts.failed + counts.unconfirmed - counts.past_window - len(told)) > 0:
        found.append(_NOT_NAMED.format(more=more))
    if named:
        found.append(_telling(_FAILED_WHY if refusals else _FAILED, [save.outcome for save in named]))
    return [*found, FULL_LINE] if counts.full else found


@dataclass(frozen=True, slots=True)
class RecallLines:
    """What the notice of a compact recall says, read back from its lines."""

    #: The lines that every form gives alike.
    counts: tuple[str, ...]
    #: Whether the count line says that the review tells how to clear a save.
    clears: bool
    #: What the notice says of each save that it names, by the save's reference.
    saves: dict[str, dict[str, Any]]
    #: How many saves the reply says that it does not name.
    unnamed: int


#: One line of `recall_lines` that names a save: its first sentence, what follows it, and its reference.
_SAVE_LINE = re.compile(
    r'(?P<told>[^"]*?(?:"(?P<title>.+?)"|a save with no title)(?: was not saved\.|\. It may have landed\.|\.))'
    r"(?: (?P<more>.+?))? (?:\((?P<ref>\S+)\)|Diagnostics: (?P<known>\S+) (?P<refuser>\S+ .+?)(?:: (?P<words>.+))?)")


def read_recall_lines(notice: str | None) -> RecallLines | None:
    """The notice of a compact recall read back; None when it holds a line that `recall_lines` does not write."""
    said = notice.split("\n") if notice else []
    full = [said.pop()] if said and said[-1] == FULL_LINE else []
    if not said:
        return RecallLines(tuple(full), False, {}, 0)
    first, *said = said
    counts = [first.replace(_CLEARS, "", 1)]
    if said and said[0] == _CHECK_FIRST:
        counts.append(said.pop(0))
    tell = said.pop() if said and said[-1] in _TELLINGS else None
    whole = _TELLINGS.get(tell, False)
    more = re.fullmatch(_NOT_NAMED.format(more=r"(\d+)"), said[-1]) if said else None
    if more:
        said.pop()
    read, first_step, owed = [], None, 0
    for line in said:
        if led := _STEP_FIRST.fullmatch(line):
            count = int(led[1] or 1)
            first_step = next(({"read_first": first, "queued": queued} for first in (True, False) for queued in (True, False)
                               if line == _step_first(count, read_first=first, queued=queued)), None)
            if owed or first_step is None:
                return None
            owed = count
            continue
        read.append(_read_save_line(line, whole=whole, led=first_step if owed else None))
        owed = max(0, owed - 1)
    if owed or None in read or bool(read) != (tell is not None) or len(saves := dict(read)) != len(read):
        return None
    if saves and tell != _telling(_FAILED_WHY if whole else _FAILED, [save["outcome"] for save in saves.values()]):
        return None
    return RecallLines((*counts, *full), _CLEARS in first, saves, int(more[1]) if more else 0)


def _read_save_line(line: str, *, whole: bool, led: Mapping[str, bool] | None = None) -> tuple[str, dict[str, Any]] | None:
    """The reference in one line of `recall_lines` and what the line says of the save; None for another line.

    `whole` says that the notice has room for the refusals. What the `unsettled_writes` block can say of a save, too, has
    the block's name and words: `title`, `refusal` and `next_step`. `step` and `refused` stand in a notice alone.
    `led` says which settle step stands before the line, and the save reads as if its own line gave that step.
    """
    from .write_intake import _KEPT_CHECK
    from .write_intake_settle import NOT_LANDED_CODE

    found = _SAVE_LINE.fullmatch(line)
    if found is None or whole != bool(found["known"]) or led is not None and found["more"]:
        return None
    more = (found["more"] or "") if led is None else _settle(found["title"], **led)
    # Written once more: only what `_named_line` gives for a save counts as read. The held candidate and the review's
    # call, which each surface spells for itself, stay open.
    code = found["refuser"].split(" ")[0] if whole else None
    for outcome, why in ((NOT_SAVED, {}), (NOT_SAVED, {"queued": True, "later": True}),
                         (NOT_SAVED, {"queued": True, "held": "\0"}), (NOT_SAVED, {"queued": True}),
                         *((NOT_CONFIRMED, {"queued": queued, "read_first": first})
                           for queued in (False, True) for first in (True, False)),
                         (SAVED_FOLLOW_UP_FAILED, {})):
        save = replace(Named(found["known"] or found["ref"], 0, outcome, "", found["title"],
                             code, None, None, None, None), **why)
        told = _named_line(save, refusal=False, step=False, offer=False)
        step = re.escape(_named_line(save, refusal=False, offer=False)[len(told) + 1:])
        for varies in ("\0", _review_route()):
            step = step.replace(re.escape(varies), ".+")
        ends = re.fullmatch(f"(?P<reason>.*?) ?(?P<step>{step})" if whole else f"(?P<reason>)(?P<step>{step}|)", more)
        if led is not None and outcome != NOT_CONFIRMED:
            continue
        if told != found["told"] or ends is None or bool(ends["reason"]) != (whole and outcome == NOT_SAVED):
            continue
        reason = ends["reason"]
        says = {"title": save.label, "outcome": outcome}
        if ends["step"]:
            # The block gives the step of an unconfirmed save, too, but not the words that a notice puts before it.
            step = ends["step"]
            if outcome == NOT_CONFIRMED:
                says["next_step"] = step.removeprefix(_KEPT_CHECK).strip()
                step = _KEPT_CHECK if step.startswith(_KEPT_CHECK) else ""
            if step:
                says["step"] = step
        if whole:
            says["refused"] = (found["refuser"], found["words"], reason)
            refusal = _sentences(found["words"] or "", "" if reason == _NO_REASON else reason)
            if refusal and outcome == NOT_SAVED and code != NOT_LANDED_CODE:
                says["refusal"] = refusal
        return save.ref, says
    return None


def agree(one: str | None, other: str | None) -> bool | None:
    """Whether the notices of two processes tell one caller the same. None when nobody can say: one of them could not
    count the saves, or had no time for the names that the other gives (``Counts.named``). The notices of two compact
    recalls differ by the room of their replies, too: `write_intake_recall.agree`. Of a wrong save only one reply tells."""
    from . import save_findings

    if one == other:
        return True
    (mine, has_wrong), (its, had_wrong) = save_findings.split(one), save_findings.split(other)
    if has_wrong or had_wrong:
        return None if agree(mine, its) is not False else False
    if UNKNOWN_LINE in (one, other):
        return None
    said = [(notice or "").split("\n") for notice in (one, other)]
    counts = [[first, *(line for line in rest if line == FULL_LINE)] for first, *rest in said]
    return None if counts[0] == counts[1] and counts[0] in said else False


def in_full(notice: str | None) -> bool:
    """Whether this is a notice of `lines` that points to the review or names its saves, which has one form alone."""
    first, *rest = (notice or "").split("\n")
    return notice != UNKNOWN_LINE and (
        first.endswith("; see review.") or any(line.startswith("Diagnostics: ") for line in rest))


def _review_route() -> str:
    """The call, spelled for the serving surface, that lists every saved failure with its reason."""
    from . import write_intake

    return write_intake.review_route()


def _diagnostics(save: Named, *, titled: bool = True) -> str:
    """The reference, code, tool, title and the refusal's own words of one named save, for the agent's tools.

    The title ties the reference to the save's line above; `titled` is False on the save's own line.
    """
    from . import write_intake
    from .write_intake_settle import named

    words = f": {_clip(save.message)}" if save.message else ""
    title = f" {named(save.label)}" if titled and save.label else ""
    tool = write_intake._listed_tool(save.command)  # noqa: SLF001
    return f"{save.ref} {save.code or save.outcome} {tool}{title}{words}"


def _all_diagnostics(named: Sequence[Named]) -> list[str]:
    """Each named save's diagnostics. A save refused in the words of the one before it says `the same` for them."""
    before = [None, *(save.message for save in named)]
    return [_diagnostics(replace(save, message="the same") if save.message and save.message == last else save)
            for save, last in zip(named, before, strict=False)]


@dataclass(frozen=True, slots=True)
class _Read:
    """One caller's count rows at one store version, with the grace deadlines of its kept rows."""

    failed: int
    unconfirmed: int
    open_kept: int
    #: When each open kept row still in its grace was named, as the read found them.
    told: tuple[float, ...]
    full: bool
    #: The newest failed and kept saves of the registration, newest first.
    named: tuple[Named, ...] = ()
    #: When the read gave up on its names at the time bound; None when they finished.
    names_dropped_at: float | None = None
    #: Failed and kept saves of the registration that were already past `RETIRE_SECONDS` when the read ran.
    retired: int = 0
    #: When the oldest save that the read still announces passes `RETIRE_SECONDS`; None when it announces none.
    retire_at: float | None = None
    #: Whether this read retires saves at all: when it cannot reach every save, it retires none and names all.
    retiring: bool = False
    #: Counted saves that were already past their naming window when the read ran, and whether one can be gathered.
    past_window: int = 0
    gather_past: bool = False
    #: The naming window the read used, and when the oldest save it still names passes it; None when none will.
    window: float = 0.0
    window_edge: float | None = None

    def retires(self, now: float) -> bool:
        """Whether a save that this read announces has passed `RETIRE_SECONDS`, or one it names its window, since it ran."""
        return ((self.retire_at is not None and now >= self.retire_at)
                or (self.window_edge is not None and now >= self.window_edge))

    def retry_names(self, now: float) -> bool:
        """Whether this read went without its names and enough time has passed to try them again."""
        return self.names_dropped_at is not None and now - self.names_dropped_at >= _NAMES_RETRY_SECONDS

    def counts(self, now: float) -> Counts:
        from .write_intake_kept import GRACE_SECONDS

        in_grace = sum(1 for told_at in self.told if told_at > now - GRACE_SECONDS)
        announced = [save for save in self.named
                     if (save.told_at is None or save.told_at <= now - GRACE_SECONDS)
                     and not (self.retiring and save.retired(now))]
        # A save whose window ended since the read is counted, not named, as the next read will have it.
        past = [save for save in announced if self.retiring and save.past_window(now, self.window)]
        named = tuple(save for save in announced if save not in past)[:NAMED_LIMIT]
        failed = max(0, self.failed + self.open_kept - in_grace - self.retired)
        return Counts(failed=failed, unconfirmed=self.unconfirmed, full=self.full, named=named,
                      windowed=self.retired > 0, past_window=min(failed, self.past_window + len(past)),
                      gather_past=self.gather_past or any(save.can_gather for save in past))


class _Ask:
    """One caller's refresh. Every reply for that caller joins it until the refresh starts, then waits on it."""

    __slots__ = ("done", "fresh", "read")

    def __init__(self) -> None:
        self.done = threading.Event()
        #: True once the refresh succeeded; `read` is then the caller's read, or None while the vault has no store.
        self.fresh = False
        self.read: _Read | None = None


class _DeadlineConnection:
    """A connection facade whose every statement gets only the refresh's remaining lock-wait time."""

    def __init__(self, conn: sqlite3.Connection, deadline: float) -> None:
        self._conn = conn
        self._deadline = deadline

    def execute(self, sql: str, parameters=(), /):
        remaining = max(0, int((self._deadline - time.monotonic()) * 1000))
        self._conn.execute(f"PRAGMA busy_timeout={remaining}")
        return self._conn.execute(sql, parameters)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


class _Counter:
    """One vault's cached counts in this process, refreshed by one background thread on a connection of its own.

    Only the refresh thread writes the connection, the cache and the failure state. A reply reads the cache and the
    failure state without the lock: each read is one lookup, and a reply that misses an update uses the last counts.
    """

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root
        #: Guards the asked refreshes and the thread's start. It is never held while a refresh runs.
        self.lock = threading.Lock()
        self.wake = threading.Condition(self.lock)
        self.asked: dict[tuple[str, ...], _Ask] = {}
        self.thread: threading.Thread | None = None
        #: When the last thread start failed; None before the first failure and after a start succeeds.
        self.thread_failed_at: float | None = None
        self.conn: sqlite3.Connection | None = None
        self.opened: tuple[int, int] | None = None
        self.observed_store = False
        #: Each caller's last read, with the `data_version` it was read at on the open connection.
        self.cached: dict[tuple[str, ...], tuple[int | None, _Read]] = {}
        self.failed_since: float | None = None
        self.retry_at = 0.0
        self.delay = _RETRY_FIRST_SECONDS

    def counts(self, scopes: tuple[str, ...]) -> Counts | None:
        """The caller's counts from a refresh that starts after this call, or the last counts after `_READ_SECONDS`."""
        asked_at = time.monotonic()
        if not self.lock.acquire(timeout=_LOCK_SECONDS):
            return self._last(self.cached.get(scopes), time.monotonic())
        try:
            if asked_at < self.retry_at:
                return self._last(self.cached.get(scopes), asked_at)
            # Not the refresh that runs now: it may have read the store before a failure that this reply must name.
            ask = self.asked.get(scopes)
            if ask is None:
                ask = self.asked[scopes] = _Ask()
                self.wake.notify()
            if not self._start():
                # No thread serves the ask while a failed start backs off: answer now, and so does any other waiter.
                self.asked.pop(scopes, None)
                ask.done.set()
                return self._last(self.cached.get(scopes), asked_at)
        finally:
            self.lock.release()
        if ask.done.wait(max(0.0, asked_at + _READ_SECONDS - time.monotonic())) and ask.fresh:
            return ask.read.counts(time.time()) if ask.read is not None else None
        return self._last(self.cached.get(scopes), time.monotonic())

    def _start(self) -> bool:
        """Start the refresh thread on first use, or again if it ended; whether a thread now runs."""
        if self.thread is not None and self.thread.is_alive():
            return True
        # A process that cannot start a thread would otherwise log a traceback on every reply.
        if (self.thread_failed_at is not None
                and time.monotonic() - self.thread_failed_at < _RETRY_MOST_SECONDS):
            return False
        # One thread for the life of the process, not one per refresh: on a busy service a thread start alone
        # takes most of a reply's wait.
        # An empty context: the thread serves every caller, so no request's context may reach its reads.
        thread = threading.Thread(target=contextvars.Context().run, args=(self._refresh_loop,),
                                  name="exomem-save-notice", daemon=True)
        try:
            thread.start()
        except RuntimeError:
            if self.thread_failed_at is None:
                log.warning("the save notice could not start its refresh thread", exc_info=True)
            else:
                log.debug("the save notice could not start its refresh thread")
            self.thread_failed_at = time.monotonic()
            return False
        self.thread_failed_at = None
        self.thread = thread
        return True

    def _refresh_loop(self) -> None:
        while True:
            with self.wake:
                while not self.asked:
                    self.wake.wait()
                scopes = next(iter(self.asked))
                ask = self.asked.pop(scopes)
            try:
                self._refresh(scopes, ask)
            finally:
                ask.done.set()

    def _refresh(self, scopes: tuple[str, ...], ask: _Ask) -> None:
        """Read one caller's counts into the cache, and into `ask` when the read succeeds."""
        started = time.monotonic()
        if started < self.retry_at:
            # Asked before a failure that the backoff now covers: its replies use the last counts.
            return
        deadline = started + _REFRESH_SECONDS
        phase = "connect"
        try:
            conn = self._current(deadline)
            if conn is None:
                ask.fresh = True
                return
            phase = "read"
            # After `_current`: a new connection voids the cached versions, which another connection's do not match.
            hit = self.cached.get(scopes)
            current = self._read_current(conn, scopes, hit, deadline, started)
        except Exception as error:  # noqa: BLE001 - an unreadable intake shows as unknown
            self._failed(phase, error, started)
            return
        if current is not hit:
            if len(self.cached) >= _CACHED_CALLERS:
                self.cached.clear()
            self.cached[scopes] = current
        self.failed_since, self.retry_at, self.delay = None, 0.0, _RETRY_FIRST_SECONDS
        ask.read, ask.fresh = current[1], True

    def _read_current(
        self, conn: sqlite3.Connection, scopes: tuple[str, ...], hit: tuple[int | None, _Read] | None,
        deadline: float, started: float,
    ) -> tuple[int | None, _Read]:
        """The caller's read at the store's current version: `hit` while no commit shows, else a new read."""
        from . import write_intake

        # SQLite's busy timeout is per statement, so each statement gets only the time left.
        write_intake._limit_sqlite_work(conn, deadline)  # noqa: SLF001
        bounded = _DeadlineConnection(conn, deadline)
        try:
            version = bounded.execute("PRAGMA data_version").fetchone()[0]
            names_only = hit is not None and hit[0] == version
            if (names_only and not hit[1].retry_names(time.monotonic())
                    and not hit[1].retires(time.time())):
                return hit
            try:
                bounded.execute("BEGIN")
                return version, _read(bounded, scopes, deadline)
            except Exception as error:
                if not names_only or not write_intake._store_contention(error):  # noqa: SLF001
                    raise
                # No commit since `hit`, so its counts still stand; its names wait for the next try.
                log.warning("the save notice kept its counts: reading its names again failed after %d ms (%s: %s)",
                            (time.monotonic() - started) * 1000, type(error).__name__, error)
                return version, replace(hit[1], names_dropped_at=time.monotonic())
        finally:
            conn.set_progress_handler(None, 0)
            if conn.in_transaction:
                conn.rollback()

    def _failed(self, phase: str, error: Exception, started: float) -> None:
        """Record a failed refresh: the last counts stand for a while, and the next refresh waits out a backoff."""
        from . import write_intake

        now = time.monotonic()
        contention = write_intake._store_contention(error)  # noqa: SLF001
        # The backoff limits this to one line a second at most, and fewer as the failures go on.
        log.warning("the save notice could not refresh its counts: the %s failed after %d ms (%s: %s)",
                    phase, (now - started) * 1000, type(error).__name__, error)
        if self.failed_since is None:
            self.failed_since = now
        self.retry_at = now + self.delay
        self.delay = min(self.delay * 2, _RETRY_MOST_SECONDS)
        if not contention:
            # A fault may lie in the connection. A bound or a held lock leaves it, and its cached versions, usable.
            self._close()

    def _current(self, deadline: float) -> sqlite3.Connection | None:
        """Return the read connection, or no store if this counter has never found one."""
        from . import write_intake

        try:
            stat = os.stat(write_intake.store_path(self.vault_root))
        except FileNotFoundError:
            if self.observed_store:
                raise
            return None
        self.observed_store = True
        if self.conn is None or self.opened != (stat.st_dev, stat.st_ino):
            self._close()
            self.conn = write_intake.connect(self.vault_root, mode="read", deadline=deadline)
            self.conn.isolation_level = None
            self.opened = (stat.st_dev, stat.st_ino)
        return self.conn

    def _close(self) -> None:
        if self.conn is not None:
            self.conn.close()
        self.conn, self.opened = None, None
        # Another connection's `data_version` is not comparable: every caller reads again.
        self.cached = {scopes: (None, read) for scopes, (_version, read) in self.cached.items()}

    def _last(self, hit: tuple[int | None, _Read] | None, now: float) -> Counts:
        """Reuse a recent positive notice. Only a fresh read can establish silence."""
        failing = now - self.failed_since if self.failed_since is not None else None
        if hit is not None and (failing is None or failing < _UNKNOWN_AFTER_SECONDS):
            counts = hit[1].counts(time.time())
            if counts.failed or counts.unconfirmed or counts.full:
                return counts
        return Counts(unknown=True)


def _ranges(scopes: tuple[str, ...]) -> list[tuple[str, str]]:
    """The key ranges that hold the caller's counts: each own scope, then its client registration.

    A later sign-in of the same client has a scope of its own under the registration's range, so a
    failure under the earlier one stays the registration's. An own scope outside the range, such as the
    local owner's, is a range of one scope. The ranges are disjoint, so no scope counts twice.
    """
    span = _span(scopes)
    own = [_point(scope) for scope in scopes if span is None or not span[0] <= scope < span[1]]
    return [*own, span] if span is not None else own


def _span(scopes: tuple[str, ...]) -> tuple[str, str] | None:
    from . import write_intake_access

    return write_intake_access.registration_range(scopes[0])


def _point(scope: str) -> tuple[str, str]:
    """The key range that holds `scope` and nothing else: no string sorts between a string and itself plus NUL."""
    return scope, scope + "\0"


def _sum(conn: sqlite3.Connection, table: str, column: str, ranges: list[tuple[str, str]], *, state: str | None = None) -> int:
    """`column` summed over the count rows of `table` in `ranges`: one aggregate for each range."""
    extra = "" if state is None else " AND state = ?"
    return sum(conn.execute(
        f"SELECT COALESCE(SUM({column}), 0) FROM {table} WHERE scope >= ? AND scope < ?{extra}",
        (low, high, *(() if state is None else (state,))),
    ).fetchone()[0] for low, high in ranges)


def _read(conn: sqlite3.Connection, scopes: tuple[str, ...], deadline: float | None = None) -> _Read:
    """The registration's counts and its newest failed saves in one read transaction, under the read bound.

    Each count is one range aggregate over the registration's scopes, so a read costs the same number of
    statements however many scopes and saves it holds. A read whose names run past `deadline` keeps its
    counts and goes without them; one whose counts run past it fails, as an unreadable intake does.
    """
    from . import write_intake, write_intake_access, write_intake_kept

    told_before = time.time() - write_intake_kept.GRACE_SECONDS
    if not write_intake_access.indexed(conn):
        raise sqlite3.OperationalError("intake receipt count projection is incomplete")
    if not write_intake_kept.ready(conn):
        raise sqlite3.OperationalError("intake kept count formula is out of date")
    limits = write_intake_kept.Limits.configured()
    ranges = _ranges(scopes)
    failed_rows = _sum(conn, "intake_receipt_counts", "n", ranges, state=write_intake.FAILED)
    # The receipt counts hold every failed row of the registration, outcome-unknown ones included.
    unconfirmed = _sum(conn, "intake_unknown_counts", "n", ranges)
    open_kept = _sum(conn, "intake_kept_totals", "open_kept", ranges)
    full = False
    for scope in scopes:
        # A cap is the caller's own: another login's kept rows do not fill its room.
        totals = write_intake_kept._totals(conn, scope)  # noqa: SLF001
        full = full or write_intake_kept._full(limits, *totals, 1) is not None  # noqa: SLF001
    told: list[float] = []
    if open_kept > 0:
        for low, high in ranges:
            # A literal state, not a parameter: SQLite uses a partial index only for its own predicate.
            told += [told_at for (told_at,) in conn.execute(
                "SELECT told_at FROM intake INDEXED BY intake_kept_grace WHERE scope >= ? AND scope < ? "
                "AND state = 'kept' AND superseded_at IS NULL AND told_at > ? LIMIT ?",
                (low, high, told_before, open_kept),
            )]
    if deadline is not None and time.monotonic() >= deadline:
        raise TimeoutError("save notice refresh timed out")
    holding, candidates, retire = {}, [], Retirement.none(time.time())
    if failed_rows + open_kept > 0:
        holding, candidates, complete = _holding(conn, scopes)
        try:
            if complete:
                retire = _aged(conn, holding, candidates, time.time())
            if deadline is not None and time.monotonic() >= deadline:
                raise sqlite3.OperationalError("interrupted: the age read ran past the read bound")
        except sqlite3.OperationalError:
            # Like the names: the counts above are complete, so a slow age read leaves them unretired, as before.
            log.warning("the save notice went without retiring old saves: the read ran past its bound",
                        exc_info=True)
            retire = Retirement.none(time.time())
    try:
        named = _names(conn, holding, candidates, len(told), retire) if failed_rows + open_kept > 0 else ()
        if deadline is not None and time.monotonic() >= deadline:
            raise sqlite3.OperationalError("interrupted: the names ran past the read bound")
        dropped_at = None
    except sqlite3.OperationalError:
        # The names ran past the read bound. The counts above are complete, so the notice keeps them.
        log.warning("the save notice went without its names: the read ran past its bound", exc_info=True)
        named, dropped_at = (), time.monotonic()
    return _Read(failed=max(0, failed_rows - unconfirmed), unconfirmed=unconfirmed, open_kept=open_kept,
                 told=tuple(told), full=full, named=named, names_dropped_at=dropped_at,
                 retired=retire.retired, retire_at=retire.retire_at, retiring=bool(retire.scopes),
                 past_window=retire.past_window, gather_past=retire.gather_past,
                 window=retire.window, window_edge=retire.window_edge)


def retirement(conn: sqlite3.Connection, scopes: tuple[str, ...], now: float) -> Retirement:
    """The age rule's decision at `now` for the client registration of the caller `scopes`, read on `conn`.

    The save notice and the `unsettled_writes` block both take it from here, so they leave out the same saves.
    It costs the notice's bounded reads: a few range reads of the count rows, and up to two seeks of `_AGE_SCAN`
    rows for each scope that holds a failed or kept save.
    """
    holding, candidates, complete = _holding(conn, scopes)
    return _aged(conn, holding, candidates, now) if complete else Retirement.none(now)


def _holding(conn: sqlite3.Connection, scopes: tuple[str, ...],
             ) -> tuple[dict[str, set[str]], list[str], bool]:
    """The scopes of the registration that hold failed or kept saves, the candidates among them, and whether they are all.

    The scopes come from bounded reads of the count rows that hold a failed or kept save, the caller's own
    first, then at most `_CANDIDATE_SCOPES` further ones in sort order. A save in a scope beyond the candidates is
    counted, never named and never retired; the last value is False when there is one.
    """
    from . import write_intake, write_intake_kept

    span = _span(scopes)
    holding: dict[str, set[str]] = {}
    complete = True
    for low, high in [*(_point(scope) for scope in scopes), *([span] if span is not None else [])]:
        limit = 2 * (_CANDIDATE_SCOPES + len(scopes))
        found = conn.execute(
            "SELECT scope, state FROM intake_receipt_counts WHERE scope >= ? AND scope < ? AND state IN (?, ?) "
            "AND n > 0 ORDER BY scope LIMIT ?",
            (low, high, write_intake.FAILED, write_intake_kept.KEPT, limit),
        ).fetchall()
        complete = complete and len(found) < limit
        for scope, state in found:
            holding.setdefault(scope, set()).add(state)
    own = [scope for scope in scopes if scope in holding]
    candidates = own + [scope for scope in holding if scope not in own][:_CANDIDATE_SCOPES]
    return holding, candidates, complete and len(candidates) == len(holding)


def _names(conn: sqlite3.Connection, holding: dict[str, set[str]], candidates: list[str], in_grace: int,
           retire: Retirement) -> tuple[Named, ...]:
    """The newest failed and kept saves of the registration, from the `_NAMED_SCOPES` scopes that hold the newest.

    Each candidate is ranked by its newest save with up to two indexed seeks, so a recent failure is named
    whatever its scope sorts like.
    """
    from . import write_intake, write_intake_kept

    if len(candidates) > _NAMED_SCOPES:
        # Not needed while every holding scope is read anyway, which keeps the usual notice to its two seeks a scope.
        candidates = sorted(candidates, key=lambda scope: -_newest_seq(conn, scope, holding[scope]))
    named: list[Named] = []
    for scope in candidates[:_NAMED_SCOPES]:
        # A scope that retires skips its old saves here, so they cannot push a recent one out of the five.
        named += _named(conn, scope, failed=write_intake.FAILED in holding[scope],
                        kept=write_intake_kept.KEPT in holding[scope], in_grace=in_grace,
                        announced=retire.named(scope))
    named.sort(key=lambda save: -save.seq)
    return tuple(named[:NAMED_LIMIT + in_grace])


#: When a save failed: its last write to the row, because a repeated refusal moves only `updated_at`.
_FAILED_AT = "COALESCE(MAX(intake.finished_at, intake.updated_at), intake.updated_at)"
def _started(kept_columns: bool = True) -> str:
    """When a save's naming window starts, as SQL: its failure, or for a kept save the end of its grace.

    A kept row records its telling beside the write that kept it, so its grace ends `GRACE_SECONDS` after `told_at`;
    a kept row with no telling is past its grace, as the counts read it. A store from the previous release has no
    `told_at` column and no kept row, so its window starts at the failure.
    """
    from .write_intake_kept import GRACE_SECONDS

    if not kept_columns:
        return _FAILED_AT
    return (f"MAX({_FAILED_AT}, CASE WHEN intake.state = 'kept' AND intake.told_at IS NOT NULL "
            f"THEN intake.told_at + {GRACE_SECONDS} ELSE 0 END)")


#: The newest failed saves, and the newest kept ones, that one scope's age read looks at. A save past them is
#: announced as before, never retired, so the read costs the same however large the backlog grows.
_AGE_SCAN = 256


def _total(groups: Sequence[Any], column: int) -> int:
    """`column` of the grouped aggregate rows of `_aged`, summed."""
    return sum(row[column] for row in groups)


def _aged(conn: sqlite3.Connection, holding: dict[str, set[str]], candidates: list[str], now: float,
          ) -> Retirement:
    """The announced failed or kept saves past `RETIRE_SECONDS` or past their naming window, by scope, and when the next passes.

    A failed save whose outcome is unknown is never retired and has no window. Each candidate costs at most two indexed
    seeks of `_AGE_SCAN` rows, newest first. A scope whose failed or kept saves fill the scan is not read to its end. Its
    count would hold saves of every age beside the recent ones of other scopes, and the line says "in the last 7
    days", so then no scope of the registration retires or windows: a label that is sometimes false would mislead.
    """
    from . import write_intake, write_intake_access, write_intake_kept
    from .write_intake_settle import shared_dismissal_allowed

    window = naming_window_seconds()
    cutoff, named_cutoff = now - RETIRE_SECONDS, now - window
    kept_columns = write_intake_kept.ready(conn)
    # A store that no target-keyed failure has touched yet has no `later_save_at` column.
    marked = write_intake._has_table(conn, write_intake_kept.LATER_COUNTS)
    # The limit applies before the unresolved filter, so the scan bounds every row it reads. Rows are grouped by what
    # `shared_dismissal_allowed` reads, so one predicate decides what can be gathered.
    aggregate = ("SELECT error_code, commit_reached, COUNT(*), "
                 "COALESCE(SUM(failed_at < :cutoff AND NOT unresolved), 0), "
                 "COALESCE(SUM(failed_at < :cutoff AND NOT unresolved AND later), 0), "
                 "COALESCE(SUM(failed_at >= :cutoff AND started < :named AND NOT unresolved), 0), "
                 "COALESCE(SUM(failed_at >= :cutoff AND started < :named AND NOT unresolved AND later), 0), "
                 "MIN(CASE WHEN failed_at >= :cutoff AND NOT unresolved THEN failed_at END), "
                 "MIN(CASE WHEN failed_at >= :cutoff AND started >= :named AND NOT unresolved THEN started END) "
                 f"FROM (SELECT {_FAILED_AT} AS failed_at, {_started(kept_columns)} AS started, "
                 f"{'intake.later_save_at IS NOT NULL' if marked else '0'} AS later, "
                 f"{write_intake_access.unresolved_effect_sql('intake')} AS unresolved, "
                 "intake.error_code AS error_code, intake.commit_reached AS commit_reached ")
    tail = " ORDER BY {order} DESC LIMIT :limit) GROUP BY error_code, commit_reached"
    aged: dict[str, Aged] = {}
    oldest = oldest_named = None
    for scope in candidates:
        bound = {"cutoff": cutoff, "named": named_cutoff, "scope": scope, "limit": _AGE_SCAN}
        reads: dict[str, list[Any]] = {}
        if write_intake.FAILED in holding[scope]:
            reads[write_intake.FAILED] = conn.execute(
                aggregate + "FROM intake_scoped_receipts AS scope_row INDEXED BY intake_receipt_scope "
                "JOIN intake USING (seq) WHERE scope_row.receipt_scope = :scope AND scope_row.state = :state"
                + tail.format(order="scope_row.seq"), {**bound, "state": write_intake.FAILED}).fetchall()
        if write_intake_kept.KEPT in holding[scope]:
            reads[write_intake_kept.KEPT] = conn.execute(
                aggregate + "FROM intake INDEXED BY intake_kept_grace WHERE intake.scope = :scope "
                "AND intake.state = 'kept' AND intake.superseded_at IS NULL" + tail.format(order="intake.seq"),
                bound).fetchall()
        if any(sum(row[2] for row in rows) >= _AGE_SCAN for rows in reads.values()):
            return Retirement.none(now)
        gather = gather_retired = False
        for rows in reads.values():
            gather_retired = gather_retired or any(
                row[3] and shared_dismissal_allowed(row[0], bool(row[1])) for row in rows)
            # A group with a save past its window that `shared_dismissal_allowed` lets through can be gathered.
            gather = gather or any(row[5] and shared_dismissal_allowed(row[0], bool(row[1])) for row in rows)
            for row in rows:
                if row[7] is not None and (oldest is None or row[7] < oldest):
                    oldest = row[7]
                if row[8] is not None and (oldest_named is None or row[8] < oldest_named):
                    oldest_named = row[8]

        failed, kept = reads.get(write_intake.FAILED, ()), reads.get(write_intake_kept.KEPT, ())
        aged[scope] = Aged(failed=_total(failed, 3), later=_total(failed, 4), kept=_total(kept, 3),
                           past_failed=_total(failed, 5), past_later=_total(failed, 6), past_kept=_total(kept, 5),
                           gather=gather, gather_retired=gather_retired)
    return Retirement(cutoff, aged, None if oldest is None else oldest + RETIRE_SECONDS,
                      named_cutoff=named_cutoff, window=window,
                      window_edge=None if oldest_named is None else oldest_named + window,
                      kept_columns=kept_columns)


def _newest_seq(conn: sqlite3.Connection, scope: str, states: set[str]) -> int:
    """The sequence of the newest failed or kept save of `scope`, from the same indexes that `_named` seeks."""
    from . import write_intake, write_intake_kept

    newest = 0
    if write_intake.FAILED in states:
        newest = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM intake_scoped_receipts INDEXED BY intake_receipt_scope "
            "WHERE receipt_scope = ? AND state = ?", (scope, write_intake.FAILED)).fetchone()[0]
    if write_intake_kept.KEPT in states:
        newest = max(newest, conn.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM intake INDEXED BY intake_kept_grace WHERE scope = ? "
            "AND state = 'kept' AND superseded_at IS NULL", (scope,)).fetchone()[0])
    return newest


def _named_columns(conn: sqlite3.Connection) -> tuple[str, str]:
    """The columns that `_named_rows` reads of an `intake` row, and the join that supplies its title."""
    from . import write_intake, write_intake_access, write_intake_kept

    titled = write_intake._has_table(conn, "intake_titles")  # noqa: SLF001
    titles = " LEFT JOIN intake_titles AS title_row USING (seq)" if titled else ""
    # A refusal's public fields come from the stored error; a row with no valid error names none.
    reason = REFUSAL_COLUMNS + "".join(
        f", CASE WHEN json_valid(intake.error) THEN json_extract(intake.error, '$.{path}') END AS {field}"
        for field, path in (("code", "code"), ("held", "held.held_id")))
    # A store that no target-keyed failure has touched yet has no `later_save_at` column.
    marked = write_intake._has_table(conn, write_intake_kept.LATER_COUNTS)
    columns = ("intake.id, intake.seq, intake.command, intake.state, intake.error_code, intake.told_at, intake.commit_reached, "
               "intake.kept_custody AS holds_input, "
               + ("intake.later_save_at IS NOT NULL AS later, " if marked else "0 AS later, ")
               + f"{write_intake_access.unresolved_effect_sql('intake')} AS unresolved, "
               + write_intake_kept.unknown_columns(conn)
               + f"{_FAILED_AT} AS failed_at, {_started(write_intake_kept.ready(conn))} AS started_at, "
               + f"{'title_row.title' if titled else 'NULL'} AS title{reason}")
    return columns, titles


def _named(conn: sqlite3.Connection, scope: str, *, failed: bool, kept: bool, in_grace: int,
           announced: tuple[str, tuple[float, ...]] = ("", ())) -> list[Named]:
    """The scope's newest failed and kept saves, in at most two indexed seeks of a few rows each.

    A kept save still in its grace is read too, so that it is named once its grace ends with no
    store change; the notice drops it until then.
    """
    from . import write_intake

    columns, titles = _named_columns(conn)
    # A scope that retires names only saves inside their window or unknown: the count leaves the others out.
    recent, since = announced
    rows = []
    if failed:
        rows += conn.execute(
            f"SELECT {columns} FROM intake_scoped_receipts AS scope_row INDEXED BY intake_receipt_scope "
            f"JOIN intake USING (seq){titles} WHERE scope_row.receipt_scope = ? AND scope_row.state = ?{recent} "
            "ORDER BY scope_row.seq DESC LIMIT ?", (scope, write_intake.FAILED, *since, NAMED_LIMIT),
        ).fetchall()
    if kept:
        rows += conn.execute(
            f"SELECT {columns} FROM intake INDEXED BY intake_kept_grace{titles} WHERE intake.scope = ? "
            f"AND intake.state = 'kept' AND intake.superseded_at IS NULL{recent} "
            "ORDER BY intake.seq DESC LIMIT ?", (scope, *since, NAMED_LIMIT + in_grace),
        ).fetchall()
    return _named_rows(rows)


def _named_rows(rows: list[sqlite3.Row]) -> list[Named]:
    from . import write_intake, write_intake_kept
    from .write_intake_settle import shared_dismissal_allowed

    return [Named(
        ref=write_intake.ref_for(row["id"]), seq=row["seq"], outcome=_outcome(row),
        command=row["command"],
        # One line, so that a title never starts a line of its own in the notice.
        label=" ".join(row["title"].split()) or None if isinstance(row["title"], str) else None,
        code=row["code"], message=row["message"], remediation=row["remediation"],
        held=row["held"] if isinstance(row["held"], str) and row["held"] else None,
        # A kept row with no recorded telling is past its grace, as the counts read it.
        told_at=row["told_at"] if row["state"] == write_intake_kept.KEPT and row["told_at"] else None,
        queued=not row["holds_input"], later=bool(row["later"]), read_first=bool(row["read_first"]),
        failed_at=row["failed_at"], started_at=row["started_at"],
        can_gather=shared_dismissal_allowed(row["error_code"], row["commit_reached"]),
    ) for row in rows]


def _touched_by_call(vault_root: Path, scopes: tuple[str, ...], counts: Counts, ids: tuple[str, ...]) -> Counts:
    """`counts` with the saves that this call resent or settled named in full, whatever their age.

    The call reached each one through its own access checks. The read still holds the caller's registration to the
    rows it names, and a failed read leaves the counts as they are: the call's own reply carries its outcome.
    """
    from . import write_intake

    now = time.time()
    try:
        deadline = time.monotonic() + write_intake._UNSETTLED_READ_SECONDS  # noqa: SLF001
        with write_intake._store(vault_root, mode="read", deadline=deadline) as conn:  # noqa: SLF001
            write_intake._limit_sqlite_work(conn, deadline)  # noqa: SLF001
            conn.execute("BEGIN")
            columns, titles = _named_columns(conn)
            rows = [row for intake_id in ids for low, high in _ranges(scopes) for row in conn.execute(
                f"SELECT {columns} FROM intake JOIN intake_scoped_receipts AS scope_row USING (seq){titles} "
                "WHERE intake.id = ? AND scope_row.receipt_scope >= ? AND scope_row.receipt_scope < ? "
                "AND intake.state IN ('failed', 'kept') AND intake.superseded_at IS NULL",
                (intake_id, low, high)).fetchall()]
    except Exception:  # noqa: BLE001 - an unreadable store leaves the counts, and the call's reply its own outcome
        log.debug("the save notice could not read the saves that this call touched", exc_info=True)
        return counts
    window = naming_window_seconds()
    known = {save.ref for save in counts.named}
    added = [save for save in _named_rows(rows) if save.ref not in known]
    # A save that this call names in full is no longer one that only the count line covers.
    past = sum(1 for save in added if not save.retired(now) and save.past_window(now, window))
    return replace(counts, named=(*added, *counts.named), past_window=max(0, counts.past_window - past))


def _outcome(row: sqlite3.Row) -> str:
    from . import write_intake_access

    if row["error_code"] == write_intake_access.CONFIRMED_CLEANUP:
        return SAVED_FOLLOW_UP_FAILED
    return NOT_CONFIRMED if row["unresolved"] else NOT_SAVED


_COUNTERS: dict[Path, _Counter] = {}
_COUNTERS_LOCK = threading.Lock()


def _counter(vault_root: Path) -> _Counter:
    root = Path(vault_root).resolve()
    with _COUNTERS_LOCK:
        counter = _COUNTERS.get(root)
        if counter is None:
            counter = _COUNTERS[root] = _Counter(root)
        return counter


def caller_counts(vault_root: Path, who: Any) -> Counts | None:
    """What the notice tells caller `who` of the serving process, or None when it hears nothing.

    The notice requires a drainer, a direct owner and a way for the person to review a save.
    """
    from . import write_intake, write_intake_kept

    if write_intake.drainer_for(vault_root) is None or not write_intake_kept.person_parts_on():
        return None
    if write_intake.unverified_acceptance():
        # The notice counts the caller's other saves, which a login the service could not verify may not learn.
        return None
    scopes = write_intake._unsettled_scopes(who)  # noqa: SLF001
    if not scopes:
        return None
    counts = _counter(vault_root).counts(scopes)
    delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
    if counts is not None and not counts.unknown and delivery is not None and delivery.touched:
        counts = _touched_by_call(vault_root, scopes, counts, tuple(sorted(delivery.touched)))
    if counts is not None and counts.named and not write_intake._stored_details_admitted(  # noqa: SLF001
        vault_root, who,
    ):
        # Names are stored display text: the caller needs a current unrestricted disclosure basis.
        counts = replace(counts, named=())
    return counts


def save_notice(vault_root: Path, who: Any, carries: Callable[[], bool] = lambda: True) -> str | None:
    """The notice for caller `who` of the serving process, or None when it hears nothing. `carries` says whether the reply
    has a place for it: a wrong save is told a few times only, and a notice that nobody gets is none of them.

    A signed login's names leave only after the transport's final login check: the delivery keeps the notice
    without them, and `without_names` puts it in their place when that check cannot release them.
    """
    from . import save_findings, write_intake, write_intake_access

    counts = caller_counts(vault_root, who)
    wrong = save_findings.said(vault_root, who, carries=carries)
    delivery = write_intake._RECEIPT_DELIVERY.get()  # noqa: SLF001
    found = [*wrong.lines, *(lines(counts) if counts is not None else [])]
    has_names = wrong.lines != wrong.without_names or (counts is not None and bool(counts.named))
    if has_names and who is not None and write_intake_access.needs_authoritative_release(who):
        if delivery is not None:
            delivery.notice_without_names = "\n".join(
                [*wrong.without_names, *(lines(replace(counts, named=())) if counts is not None else [])])
    return "\n".join(found) if found else None


def with_save_notice(result: Any, notice: str | None) -> Any:
    """`result` with `notice` as its `save_notice`; a reply that is no object stays as it is."""
    if notice is None or not isinstance(result, Mapping) or NOTICE_KEY in result:
        return result
    return {**result, NOTICE_KEY: notice}


def without_names(result: Any, notice: str) -> Any:
    """`result` with `notice` in place of its `save_notice`, after its final login check withheld the names. An empty one is none."""
    if not isinstance(result, Mapping) or NOTICE_KEY not in result:
        return result
    return {key: notice if key == NOTICE_KEY else value for key, value in result.items() if key != NOTICE_KEY or notice}


def names_withheld(delivery: Any, reason: str) -> None:
    """Log that a save notice left with its counts only: the person sees no sign of why a failure went unnamed. A wrong save
    does not count as told by its name then (`save_findings`)."""
    from .log_events import log_event

    if delivery.on_names_withheld is not None:
        delivery.on_names_withheld()
        delivery.on_names_withheld = None
    log_event(logging.getLogger("exomem.calls"), logging.WARNING, "save_notice_names_withheld",
              fields={"reason": reason})
