"""The read door's shadow: what the engine would have answered, beside what the worker did answer (design D10).

For a command in ``shadow`` the worker answers every request, as if no door existed. The door gets a copy of the
request, and the worker's reply once that is whole. It runs the whole served flow on the copy, except that it writes no
receipt and nothing leaves, and it compares the two replies here with the judge of the conformance scoreboard.

One row per attempt says what became of it, in a private store beside the vault's other state. For two
replies that differ the row names the classes, which are JSON paths, and holds the request, so that somebody can look into
it. Of a turn, a conversation and the people of a search it holds only the length (``named``). No row holds a value from a
reply, nor a name that its owner gave a field. Every other request leaves no row,
only a count (``Tally``), so no other caller can push a row out. ``Shadow.summary`` adds both up for the service status,
and names every reason that still forbids a switch.

For a command that is ``on``, the door keeps some of the replies that it served, and the worker answers the same request
after the caller has the reply (``DoorUpstream.compare_served``). These pairs are judged, kept and counted here as well.
Once a second read confirms that such a reply was wrong, the store also keeps that the worker answers the command for the
rest of this release (``Shadow.withdrawn``), so that a door that starts again still knows it, and that of the next release,
which begins with the command in the shadow.

A change of the store between the two reads explains a difference as well as a fault does, and so does a save that failed
between them, which each process tells the caller of. Both then read once more. Keep both observations and count the
request only once, with its original timings. A governance difference counts at once in a reply that a caller got, and in a
second read. In the first read of a shadow, a change of the store or of a rule has both read once more: a page that was
saved or closed to the caller between the two reads looks like one that the engine should have kept back.

After a save the worker serves the map of an earlier build until its next one is ready, and the engine reads the rows as
they stand. That excuses nothing: a difference beside such a map only waits (``WORKER_BEHIND``). The worker answers once
more without that map, and the engine's first reply is compared with that answer, whole and by the rules of any other pair.

Some differences have a cause that is no fault of the engine: a worker without a list of the vault's titles, a cut to
the caller's size, a search that was cut short. Such an excuse takes out of the comparison only the fields that its cause
explains, and the rest is compared. The door checks the engine's release evidence before the judge compares anything.
A cut leaves an answer incomplete. The judge still compares every retained entry and unrelated field.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__, call_ledger, read_door, reply_judge, sidecar_store, state_paths
from .reply_volatile import Window
from .write_intake_notice import NOTICE_KEY

log = logging.getLogger(__name__)

SIDECAR_NAME = ".read-door-shadow.sqlite"
#: How many rows the store keeps, the newest ones, so that it cannot grow without end. An older read stays in every count,
#: by its reason, its verdict and its classes; only its request goes, so nobody can repeat it from here.
KEPT_ROWS = 20_000
#: The same for a read that forbids a switch, which has room of its own: equal reads never push that evidence out.
KEPT_BLOCKING = 5000
#: How many of the last answered reads the times in the status come from.
_TIMED_ROWS = 1000
#: The budgets for which the status says what a caller would wait, beside the command's own (``read_door.budget_ms``).
#: Each leaves the engine some time beside what the door keeps for itself.
_BUDGETS_MS = (500, 1000, 2000, 4000)

#: What a switch needs: this many comparisons, of this many different requests, and so many equal replies among a
#: thousand of them.
ENOUGH_READS = 1000
ENOUGH_REQUESTS = 100
EQUAL_IN_A_THOUSAND = 999
#: Of the answers that the engine gave, how many in a hundred may go without a full comparison, for whatever reason: past
#: it, the equal ones may be the easy ones. A read that it handed back is no answer: Python answers its caller.
NOT_COMPARED_IN_A_HUNDRED = 10
#: Independent of the release and the request scrubber. Unversioned comparisons have judge zero.
JUDGE = 3
#: How far a file's time may lie behind the clock: the kernel stamps a file with its last tick.
_FILE_TICK_SECONDS = 0.01

#: The code that a refusal's text begins with. What follows it may quote the vault.
_CODE = re.compile(r"(?:Error calling tool '\w+': )?([A-Z][A-Z0-9_]+)(?::|$)")  # nosemgrep: ep-word-regex -- an error's own form
#: The refusals of a worker that had no time for the read. Every other refusal is a decision about the read, the caller or
#: the store, so an engine that answered all the same differs from it.
_NO_TIME = frozenset({  # nosemgrep: ep-word-set -- the product's own error codes
    "LINK_INDEX_WARMING", "QUERY_BUSY", "QUERY_TIMEOUT", "RETRIEVAL_INDEX_WARMING",
})

#: The refusal of a worker whose store has an unfinished change, such as the create of a collection. It counts apart: an
#: engine that answers in the middle of that change may be wrong.
_BUSY = "COLLECTION_STORE_BUSY"

#: The verdict on a read that the door handed back when only its own release kept something back.
ONLY_THE_DOOR = "only_the_door_kept_back"
#: The verdicts of a comparison. Every other one says why there was none.
JUDGED = ("same", "differs", read_door.COLD_TITLES, ONLY_THE_DOOR)  # nosemgrep: ep-word-set -- this module's own verdicts
#: Why two replies were not compared although both are there: the store, a setting or a rule of access changed between the
#: reads (``moment``), the two processes told of failed saves differently, one had no time to count or to name them, or the
#: worker no longer knew what its read leaves to record.
STORE_MOVED, NOTICE_DIFFERED, NOTICE_UNKNOWN, MARKS_UNKNOWN = (
    "store_moved", "notice_differed", "notice_unknown", "marks_unknown")
#: Why two recalls were not compared that are equal but for the summary for the person: only one of them had room or time
#: to name its caller's saves there, and the words about the saves cannot be told apart from the others.
SUMMARY_UNKNOWN = "summary_unknown"
#: Why a search or a recall was not compared: the worker's own was cut (``read_door.CUT_SEARCH``).
WORKER_CUT = "worker_cut"
#: What a hit says of the rows that cite its page.
_CITATIONS = ("cited_by", "cited_by_count", "cited_by_count_complete", "cited_by_state")  # nosemgrep: ep-word-set -- reply fields
#: The verdict on two recalls that differ only in what a cut to a size explains, when one of them alone had to hold
#: something more: a part that its caller is told once, or a notice. The copy that asks again is told nothing once, and
#: neither is the worker.
TOLD_APART = "told_apart"
#: The verdict on two recalls that differ while the worker served the map of an earlier build (``read_door.BEHIND``). It
#: stands only when the worker could not answer without that map either.
WORKER_BEHIND = "worker_behind"
#: The verdict on such a recall when the second replies are equal and nobody judged the first one: a new process of the
#: door no longer has it, or a commit came since. The engine that gave the first may have been wrong and be right by now.
FIRST_REPLY_GONE = "first_reply_gone"
#: The verdict on a read that the door answered and whose caller the worker did not let in, when the door does not let that
#: login in either once both are asked again: it ended between the two reads.
LOGIN_ENDED = "login_ended"
#: A possible title substitution is no proof. Only Python with a current table can confirm the original packet.
TITLES_UNKNOWN = "titles_unverified"
#: Those of them after which a second read decides.
#: The verdict on a read or a search whose worker could not count yet what cites a page, not list a skill's files, or not
#: look up whom the words name, on a recall whose worker did not get to the new vocabulary, and on one whose worker had no
#: current list of titles, so that it quoted no line of a linked page or could not choose its leads (``read_door_leads``): no
#: comparison. It excuses nothing. A worker that has all this judges the same reply of the engine.
WORKER_WARMING = "worker_warming"
_ASKED_AGAIN = (
    TITLES_UNKNOWN, STORE_MOVED, NOTICE_DIFFERED, NOTICE_UNKNOWN, SUMMARY_UNKNOWN, TOLD_APART, WORKER_BEHIND,
    WORKER_CUT, WORKER_WARMING)
#: The classes that name another verdict beside a difference that it does not explain. None forbids a switch by itself.
_EXCUSES = (read_door.COLD_TITLES, TITLES_UNKNOWN, WORKER_WARMING, TOLD_APART, WORKER_CUT, WORKER_BEHIND, SUMMARY_UNKNOWN)
#: What such a worker says in place of the list. No other key stands beside the state.
_NOT_COUNTED = ({"state": "unavailable"}, {"state": "warming"})
#: The fields of a skill's block that such a worker has no answer for.
_FILES = ("files", "files_omitted", "files_omitted_exact", "files_unchecked")  # nosemgrep: ep-word-set -- the block's own fields
#: Stands in the place of a reason in the row of a reply that the door served. No share of the answered reads counts it.
SAMPLED = read_door.SERVED.decode("ascii")
#: The block of a recall that tells of its caller's own saves, beside the notice.
_SAVES = "unsettled_writes"
#: The class of two replies that tell of failed saves differently, also when both are asked twice.
NOTICE = "notice"
_NOT_COMPARED = "not_compared:"
#: The marks that say what a release or a cut took out of a reply, and nothing of what the read leaves to record.
_NO_RECORD = tuple(f"{kind}:" for kind in (
    read_door.WITHHELD, read_door.FILTERED, read_door.FILTERED_LINE, read_door.CUT_OUT,
    read_door.VOCABULARY_WON, read_door.VOCABULARY_UNREAD, "upkeep_due", "episode_due", read_door.FIT_CUT)) + (
        read_door.VOCABULARY_BASIS, read_door.FIT_BASIS, read_door.FIT_BESIDE, read_door.FIT_RESULT, read_door.RECALL_GAPS,
        read_door.CONTEXT_RECEIPT)
#: The block of a recall that tells of new vocabulary, and the marks that it leaves.
_VOCABULARY = "vocabulary_delta"
_VOCABULARY_MARKS = ("claim:", "vocabulary_proposal:")  # nosemgrep: ep-word-set -- the marks' own kinds
#: The marks of a worker that say why its reply is no measure of a part of the engine's.
_REASONS = (read_door.COLD_TITLES, read_door.COLD_LEADS, read_door.CUT_SEARCH, read_door.BEHIND, read_door.COLD_REFERENTS)

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS reads (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, release TEXT NOT NULL, command TEXT NOT NULL,
  copy TEXT,                -- the id of the copy that the door got
  canary INTEGER NOT NULL,  -- whether the service's own canary asked
  reason TEXT,              -- why the engine did not answer, NULL when it did, or 'served' when its reply had left
  verdict TEXT,             -- for an answer: same, differs, or why it was not compared; else what only the door kept back
  moved INTEGER NOT NULL,   -- whether the store changed between the two reads
  blocks INTEGER NOT NULL,  -- whether it forbids a switch
  classes TEXT, request TEXT, input TEXT, worker_ms REAL, door_ms REAL, timings TEXT,
  cut INTEGER)              -- the rule by which the request was cut, NULL from a release that had none""",
    "CREATE INDEX IF NOT EXISTS reads_by_blocks ON reads (blocks)",
    # The reads without a row. Under the class '' stand the reads, under every other class those that had it.
    """CREATE TABLE IF NOT EXISTS tallies (
  release TEXT NOT NULL, command TEXT NOT NULL, canary INTEGER NOT NULL, reason TEXT NOT NULL, verdict TEXT NOT NULL,
  class TEXT NOT NULL, since REAL NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY (release, command, canary, reason, verdict, class))""",
    # Older writers insert positional rows into tallies. Leave that table intact, also over a rollback.
    """CREATE TABLE IF NOT EXISTS judged_tallies (
  judge INTEGER NOT NULL, release TEXT NOT NULL, command TEXT NOT NULL, canary INTEGER NOT NULL,
  reason TEXT NOT NULL, verdict TEXT NOT NULL, whole INTEGER NOT NULL, class TEXT NOT NULL,
  since REAL NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY (judge, release, command, canary, reason, verdict, whole, class))""",
    # What was last decided of a command in a release: the classes that gave it back to the worker, or 'null' once it was
    # served again there. The rows stand in the order of the decisions.
    """CREATE TABLE IF NOT EXISTS withdrawn (
  release TEXT NOT NULL, command TEXT NOT NULL, since TEXT NOT NULL, classes TEXT NOT NULL,
  PRIMARY KEY (release, command))""",
)


# -- one copy ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Answer:
    """What one process answered: the tool's own result, the message around it, and the code of a refusal."""

    result: Any
    around: Any
    refused: str | None
    events: tuple[Any, ...] = ()

    @classmethod
    def read(cls, body: bytes, *, rest: bool = False) -> Answer:
        """The answer in one MCP reply, JSON or an event stream, or in one reply over ``rest``. Raises ``ValueError``
        when it holds none."""
        text = body.decode("utf-8")
        if rest:
            return cls._enveloped(_json(text))
        message, events = _message(text)
        result = message.get("result")
        if not isinstance(result, dict) or result.get("isError") is True:
            code = _CODE.match(_said(message))
            return cls(None, message, code[1] if code else "UNNAMED", events)
        structured = result.get("structuredContent")
        around = dict(result)
        if (result.get("_meta") or {}).get("fastmcp", {}).get("wrap_result"):
            if not isinstance(structured, dict) or "result" not in structured:
                raise ValueError("the wrapped reply has no result")
            around["structuredContent"] = {**structured, "result": None}
            structured = structured["result"]
        elif "structuredContent" in result:
            around["structuredContent"] = None
        if isinstance(structured, dict) and isinstance(error := structured.get("error"), dict):
            return cls(None, message, str(error.get("code") or "UNNAMED"), events)
        if isinstance(result.get("content"), list):
            around["content"] = [
                {**part, "text": _same_or_text(part["text"], structured)}
                if isinstance(part, dict) and "text" in part else part for part in result["content"]]
        return cls(structured, {**message, "result": around}, None, events)

    @classmethod
    def _enveloped(cls, envelope: Any) -> Answer:
        """The answer in the envelope of the REST facade."""
        said = envelope.get("success") if isinstance(envelope, dict) else None
        if said is False and isinstance(error := envelope.get("error"), dict):
            return cls(None, envelope, str(error.get("code") or "UNNAMED"))
        if said is not True or "data" not in envelope:
            raise ValueError("the reply answers no call")
        return cls(envelope["data"], {**envelope, "data": None}, None)


def _said(message: dict[str, Any]) -> str:
    """The text of a refusal: the tool's own, or the protocol's."""
    try:
        return str(message["error"]["message"] if "error" in message else message["result"]["content"][0]["text"])
    except (KeyError, IndexError, TypeError):
        return ""


def _json(text: str) -> Any:
    def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(items)
        if len(result) != len(items):
            raise ValueError("two fields of the reply have the same name")
        return result

    return json.loads(text, object_pairs_hook=unique)


def _message(text: str) -> tuple[dict[str, Any], tuple[Any, ...]]:
    """One result and the events around it. A single message has the same meaning over JSON and SSE."""
    if text.lstrip().startswith("{"):
        events = [("message", _json(text))]
    else:
        events = []
        # Split only on the line ends of the event stream. A JSON string can hold other separators.
        for event in text.replace("\r\n", "\n").replace("\r", "\n").split("\n\n"):
            kind, data = "message", []
            for line in event.split("\n"):
                key, _, value = line.partition(":")
                if key == "data":
                    data.append(value.removeprefix(" "))
                elif key == "event":
                    kind = value.removeprefix(" ") or "message"
                elif key in ("id", "retry"):
                    # Preserve stream controls even on a line without a message. Comments only keep the stream open.
                    events.append(((key, value.removeprefix(" ")), None))
            if data:
                events.append((kind, _json("\n".join(data))))
    for index in reversed(range(len(events))):
        kind, message = events[index]
        if isinstance(message, dict) and {"result", "error"} & message.keys():
            events[index] = (kind, None)
            return message, tuple(events)
    raise ValueError("the reply answers no call")


def _same_or_text(text: Any, structured: Any) -> Any:
    """A repeated result must repeat the presentation order too."""
    if not isinstance(text, str):
        return {"literal": text}  # A malformed text block cannot impersonate the marker below.
    try:
        if json.dumps(_json(text), ensure_ascii=False) == json.dumps(structured, ensure_ascii=False):
            return {"repeats": True}
    except ValueError:
        pass
    return text


def _reordered(left: Any, right: Any) -> bool:
    """Compare the presentation of common fields without counting an omitted field as a reordering."""
    if isinstance(left, dict) and isinstance(right, dict):
        common = [key for key in left if key in right]
        return common != [key for key in right if key in left] or any(
            _reordered(left[key], right[key]) for key in common)
    if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
        return any(_reordered(a, b) for a, b in zip(left, right, strict=True))
    return False


def _possible_titles(mine: dict[str, Any], its: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Isolate a possible title change so a different fact still counts while Python has no table.

    The engine cannot prove any title, even a link that it left as stored. Gate keeps its original reply
    for Python to check in full, with the current table and without this projection.

    Titles stand where ``commands._show_links_by_title`` puts them: in the body, in the whole file that ends with it, and
    in the text of each unit. And in the name of a page that takes it from a heading of the body."""
    from . import page_names, picture_pointers

    warm = dict(mine)
    titles: dict[str, str] = {}
    if "body" in mine:
        body, content = mine["body"], mine.get("content")
        warm["body"] = _titled(body, its.get("body"), titles)
        if isinstance(body, str) and isinstance(content, str) and content.endswith(body):
            warm["content"] = content[:len(content) - len(body)] + warm["body"]
        if "title" in mine and page_names._name_read(mine)["title"] == mine["title"]:  # noqa: SLF001 - as the worker
            warm["title"] = page_names._name_read(warm)["title"]  # noqa: SLF001 - as the worker
    units, shown = mine.get("units"), its.get("units")
    if isinstance(units, list) and isinstance(shown, list):
        warm["units"] = [
            {**unit, "text": _titled(unit["text"], other.get("text"), titles)}
            if isinstance(unit, dict) and "text" in unit and isinstance(other, dict) else unit
            for unit, other in zip(units, [*shown, *[None] * len(units)], strict=False)]
    classes = [f"$.reply.{'units[].text' if name == 'units' else name}:value" for name in warm if warm[name] != mine[name]]
    if "pictures_unchecked" not in its and mine.get("pictures_unchecked") == picture_pointers.NOT_READY:
        del warm["pictures_unchecked"]
        classes.append("$.reply.pictures_unchecked:missing")
    if not classes and mine == its:
        from . import vault

        # A cold read also cannot prove that a link should stay in path form.
        texts = [mine.get("body"), *(unit.get("text") for unit in units or () if isinstance(unit, dict))]
        if any(isinstance(text, str) and "[[" in text and vault._rewritable_wikilinks(text) for text in texts):  # noqa: SLF001
            classes.append("$.reply:links")
    return warm, classes


def _titled(stored: Any, shown: Any, titles: dict[str, str]) -> Any:
    """The text ``stored`` with the titles that ``shown`` has in place of the targets of its links, when nothing else in
    it differs; else ``stored``. ``titles`` holds what the reply shows for each target, and a target has that one title in
    every part of it. That a title is the right one is not decided here."""
    from . import vault

    if not isinstance(stored, str) or not isinstance(shown, str):
        return stored
    pieces: list[str] = []
    done = at = 0
    for link in vault._rewritable_wikilinks(stored):  # noqa: SLF001 - the links that the worker would have titled
        before = stored[done:link.start()]
        end = shown.find("]]", at + len(before))
        if end < 0 or not shown.startswith(f"{before}[[", at):
            return stored
        target, *alias = stored[link.start() + 2:link.end() - 2].split("|", 1)
        title, *named = shown[at + len(before) + 2:end].split("|", 1)
        if alias != named or target != title and vault.split_wikilink_target(target)[1] != vault.split_wikilink_target(title)[1]:
            return stored
        first = titles.setdefault(target.strip(), title.strip())
        pieces += [before, "[[", "|".join([title if title.strip() == first else first, *alias]), "]]"]
        done, at = link.end(), end + 2
    return "".join([*pieces, shown[at:]]) if shown[at:] == stored[done:] else stored


def _uncounted(mine: Any, its: Any) -> bool:
    """Whether only the engine could say what cites the page. An engine without a list of its own is not excused."""
    if not isinstance(mine, dict) or not isinstance(its, dict) or mine.get("cited_by") not in _NOT_COUNTED:
        return False
    return isinstance(block := its.get("cited_by"), dict) and block.get("state") == "ready"


def _hit_uncounted(hit: dict[str, Any], other: dict[str, Any]) -> bool:
    """``_uncounted`` for one hit of a search."""
    return ({"state": hit.get("cited_by_state")} in _NOT_COUNTED and type(other.get("cited_by_count")) is int
            and other["cited_by_count"] >= 0 and "cited_by_state" not in other
            and not any(key in hit for key in _CITATIONS if key != "cited_by_state"))


def _without_counts(mine: Any, its: Any) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Two searches without the citations of each hit that only the engine could count, or None when there is no such hit."""
    old, new = (reply.get("hits") if isinstance(reply, dict) else None for reply in (mine, its))
    if not isinstance(old, list) or not isinstance(new, list) or len(old) != len(new):
        return None
    pairs = [({key: value for key, value in hit.items() if key not in _CITATIONS},
              {key: value for key, value in other.items() if key not in _CITATIONS})
             if (named := reply_judge.entry_identity(hit)) is not None and named == reply_judge.entry_identity(other)
             and _hit_uncounted(hit, other) else (hit, other) for hit, other in zip(old, new, strict=True)]
    if all(hit is before for (hit, _), before in zip(pairs, old, strict=True)):
        return None
    return {**mine, "hits": [hit for hit, _ in pairs]}, {**its, "hits": [other for _, other in pairs]}


def _unlisted(mine: Any, its: Any) -> bool:
    """Whether only the engine could list the files of the skill that the page is. An engine that says the same of itself
    is not excused, and neither is one without a block."""
    ours, theirs = (reply.get("skill") if isinstance(reply, dict) else None for reply in (mine, its))
    return (isinstance(ours, dict) and isinstance(theirs, dict)
            and "files_unchecked" in ours and "files_unchecked" not in theirs
            and isinstance(theirs.get("files"), list))


def _quoted(mine: Any, its: Any, place: tuple[str, ...] = ()) -> tuple[Any, list[str]]:
    """The recall ``mine`` of a worker without a resolver, with the line that ``its`` quotes behind the same words. And the
    classes of the differences that this takes away. Such a worker does not find the line that holds a link. It says only
    how the two pages are related, or quotes the first text of the linked page in place of that line."""
    from .working_set import _CONNECTION_WHY_SEPARATOR, CONNECTION_WHY_MAX_CHARS

    if isinstance(mine, dict) and isinstance(its, dict):
        parts, classes = {}, []
        for key, value in mine.items():
            shown, at = its.get(key), (*place, key)
            words = (value.partition(_CONNECTION_WHY_SEPARATOR)[0]
                     if place == ("task_context", "candidates", "[]", "links", "[]") and key == "why"
                     and isinstance(value, str)
                     and mine.get("target_ref") == its.get("target_ref") else None)
            if words is not None and isinstance(shown, str) and shown != value \
                    and shown.startswith(f"{words}{_CONNECTION_WHY_SEPARATOR}") and len(shown) <= CONNECTION_WHY_MAX_CHARS:
                parts[key] = shown
                path = "".join(part if part == "[]" else f".{reply_judge.name(part)}" for part in at)
                classes.append(f"$.reply{path}:value")
            else:
                parts[key], more = _quoted(value, shown, at)
                classes += more
        return parts, classes
    if isinstance(mine, list) and isinstance(its, list):
        pairs = [_quoted(one, its[at] if at < len(its) else None, (*place, "[]")) for at, one in enumerate(mine)]
        return [one for one, _ in pairs], [cls for _, more in pairs for cls in more]
    return mine, []


def _with_quote_cost(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """Recompute only the fields whose values the changed quote actually determines."""
    from . import context_task, context_views

    leads = after["task_context"]
    if "generation" in leads:
        after = {**after, "task_context": context_task._with_generation(leads)}  # noqa: SLF001 - same rendering
    budget = before.get("budget")
    if isinstance(budget, dict) and type(budget.get("used_chars")) is int:
        delta = context_task.packet_chars(leads) - context_task.packet_chars(before["task_context"])
        after = {**after, "budget": {**budget, "used_chars": budget["used_chars"] + delta}}
        if type(whole := budget.get("serialized_chars")) is int:
            # The parts of an MCP reply that are added after this count are in both, so only the change counts.
            after["budget"]["serialized_chars"] = (
                whole + context_views.serialized_chars(after) - context_views.serialized_chars(before))
    return after


def _with_detailed_quote_cost(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """The same for a recall over MCP. With every detail it keeps these fields apart, and a short one has none of them."""
    from . import recall_summary

    details = after.get("diagnostics")
    if not isinstance(details, dict):
        return after
    whole = _with_quote_cost(recall_summary.expand(before), recall_summary.expand(after))
    details = {**details, **({"budget": whole["budget"]} if "budget" in details else {})}
    leads = (blocks := details.get("blocks") or {}).get("task_context") or {}
    if "generation" in (fields := leads.get("fields") or {}):
        fields = {**fields, "generation": whole["task_context"]["generation"]}
        details["blocks"] = {**blocks, "task_context": {**leads, "fields": fields}}
    return {**after, "diagnostics": details}


def _retained(mine: list[Any], its: list[Any], identity: Callable[[Any], Any]) -> list[tuple[int, int]] | None:
    """Match each old entry to its ordered occurrence. An extra copy of a retained entry is a difference."""
    old, new = list(map(identity, mine)), list(map(identity, its))
    if None in old or None in new:
        return None
    wanted = Counter(old)
    if any(wanted[key] and count != wanted[key] for key, count in Counter(new).items()):
        return None
    found = [(index, key) for index, key in enumerate(new) if key in wanted]
    if [key for _, key in found] != old:
        return None
    return [(ours, theirs) for ours, (theirs, _) in enumerate(found)]


def _search_cut(mine: dict[str, Any], its: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Only a lost retrieval lane and the effects it demonstrates can change the comparison."""
    from . import commands, page_citations

    old, new = mine.get("hits"), its.get("hits")
    if not isinstance(old, list) or not isinstance(new, list):
        return mine, its
    pairs = _retained(old, new, reply_judge.entry_identity)
    if pairs is None:
        return mine, its
    left, right = [], []
    for at, place in pairs:
        hit, other = old[at], new[place]
        if (at < page_citations.RECALL_HITS <= place and not any(key in other for key in _CITATIONS)
                or place < page_citations.RECALL_HITS and _hit_uncounted(hit, other)
                or at < page_citations.RECALL_HITS and place < page_citations.RECALL_HITS
                and hit.get("cited_by_count_complete") is False
                and type(hit.get("cited_by_count")) is int and type(other.get("cited_by_count")) is int
                and other["cited_by_count"] >= hit["cited_by_count"] and "cited_by_count_complete" not in other
                and hit.get("cited_by", []) == other.get("cited_by", [])[:len(hit.get("cited_by", []))]):
            hit, other = ({key: value for key, value in item.items() if key not in _CITATIONS} for item in (hit, other))
        left.append(hit)
        right.append(other)
    mine, its = {**mine, "hits": left}, {**its, "hits": right}
    if len(old) != len(new):
        for result, hits in ((mine, old), (its, new)):
            if result.get("user_summary") == commands._search_hit_summary(len(hits)):  # noqa: SLF001 - exact rendering
                result["user_summary"] = None
    # Keep any other warning, including a registry warning joined to this sentence.
    for partial in (commands._SEARCH_NOTICE_WARMING, commands._SEARCH_NOTICE_BUDGET,  # noqa: SLF001
                    commands._SEARCH_NOTICE_DEGRADED, commands._SEARCH_NOTICE_RECENT):  # noqa: SLF001
        notice = mine.get("notice") or ""
        if notice == partial or notice.startswith(partial + " "):
            if its.get("notice") != notice:
                rest = notice.removeprefix(partial).lstrip()
                if rest:
                    mine["notice"] = rest
                else:
                    del mine["notice"]
            break
    return mine, its


def _log_differences(marks: tuple[list[str], list[str]], *, cut: bool) -> tuple[list[str], tuple[list[str], list[str]]]:
    logs = [[json.loads(mark.removeprefix(read_door.QUERY_ROWS)) for mark in side
             if mark.startswith(read_door.QUERY_ROWS)] for side in marks]
    classes = []
    if len(logs[0]) != len(logs[1]):
        classes.append("$.intents.query_log:missing")
    for old, new in zip(*logs, strict=False):
        if cut and (pairs := _retained(old, new, lambda row: row[0])) is not None:
            rows = [(old[at], new[place]) for at, place in pairs]
        else:
            if [row[0] for row in old] != [row[0] for row in new]:
                classes.append("$.intents.query_log.hits:order")
            rows = list(zip(old, new, strict=False))
        for (path, kind, before), (other, other_kind, after) in rows:
            if cut and (path != other or kind != other_kind):
                classes.append("$.intents.query_log.hits:value")
            for key in before.keys() | after.keys():
                a, b = before.get(key), after.get(key)
                if a == b:
                    continue
                if key in read_door.COMPUTED_SCORES:
                    if (type(a) is not type(b) or not isinstance(a, (int, float))
                            or not reply_judge.adjacent_score(a, b)):
                        classes.append(f"$.intents.query_log.hits[].signals.{key}:value")
                elif cut:
                    classes.append("$.intents.query_log.hits[].signals:value")
    left, right = ([mark for mark in side if not mark.startswith(read_door.QUERY_ROWS)]
                   for side in marks)
    if cut and logs[0] and logs[1]:
        left, right = ([mark for mark in side if not mark.startswith("query_log:")] for side in (left, right))
    return classes, (left, right)


def _beyond(its: Any, carried: Any, left: list[str] | None) -> list[str]:
    """The pages that the engine names and ``carried`` does not. The marks of the worker (``left``) say which pages a cut
    to a size took out of its recall."""
    return [name for name in reply_judge.only_named(its, carried)
            if read_door.mark({"kind": read_door.CUT_OUT, "name": name}) not in (left or ())]


def _differences(mine: Any, its: Any, left: list[str] | None = None, kept: list[str] | None = None, *,
                 observed: tuple[Window, Window] | None = None) -> list[str]:
    """The classes of two parts of a reply, and of what the two reads leave to record. ``_beyond`` judges the pages."""
    return [diff.cls for diff in reply_judge.classify(
        {"reply": mine, "intents": {"marks": left or []}}, {"reply": its, "intents": {"marks": kept or []}}, reply_judge.name,
        observed=observed)
        if diff.cls != reply_judge.GOVERNANCE]


@dataclass(frozen=True)
class Compared:
    verdict: str
    classes: tuple[str, ...] = ()
    #: How the two replies tell of failed saves differently, if they do: ``NOTICE_DIFFERED`` or ``NOTICE_UNKNOWN``.
    notice: str | None = None
    #: Whether every page that only the engine named is one that the door's own release check had let go. Such a page may
    #: be gone, or closed to the caller, since the door read. No row keeps this.
    let_go: bool = field(default=False, compare=False)
    #: The worker and changes between reads cannot explain this release failure.
    independent_release: bool = field(default=False, compare=False)


def _unavailable(ours: Answer) -> Compared | None:
    """The verdict on a worker that could not read now: its refusal says nothing to compare with."""
    verdict = "worker_busy" if ours.refused == _BUSY else "worker_unavailable" if ours.refused in _NO_TIME else None
    return verdict and Compared(verdict, (f"$.refused.{ours.refused}",))


def _alone(kept_back: dict[str, str], left: list[str] | None) -> list[str]:
    """The classes of what only the door kept back (``Attempt.kept_back``). The worker marks what its own release
    kept back. Without that mark its reply still shows the part, or never held it: either way the engine or one of the
    two filters is wrong about what the caller may see, which is a governance difference. A worker that cannot say
    proves nothing."""
    alone = [place for mark, place in kept_back.items() if left is None or mark not in left]
    return [reply_judge.GOVERNANCE, *alone] if alone else []


def _gaps(recall: dict[str, Any], marks: list[str]) -> set[tuple[str, str]]:
    """Use the unprojected producer's lane and reason when the detail no longer travels in the reply."""
    from .recall_summary import _LIMIT_OUT_OF_TIME, comparison_gaps

    for mark in marks:
        if mark.startswith(read_door.RECALL_GAPS):
            return {tuple(gap) for gap in json.loads(mark.removeprefix(read_door.RECALL_GAPS))}
    gaps = comparison_gaps(recall)
    if not gaps and _LIMIT_OUT_OF_TIME in (recall.get("limits") or ()):
        gaps.add(("", "out_of_time"))
    return gaps


def _recall_cut(mine: dict[str, Any], its: dict[str, Any], gaps: set[tuple[str, str]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Only add entries in a lane the worker did not finish. Retained entries keep every field."""
    from . import recall_summary

    old, new = dict(mine), dict(its)
    for name, items in (("task_context", "candidates"), ("turn_slice", "items")):
        if not any(block in ("", name) for block, _ in gaps):
            continue
        before, after = old.get(name), new.get(name)
        if not isinstance(after, dict) or before is not None and not isinstance(before, dict):
            continue
        before = before or {}
        left, right = before.get(items, []), after.get(items, [])
        if not isinstance(left, list) or not isinstance(right, list):
            continue
        if (pairs := _retained(left, right, reply_judge.entry_identity)) is None:
            continue
        before = {key: value for key, value in before.items() if key != items}
        after = {key: value for key, value in after.items() if key != items}
        if left:
            before[items], after[items] = left, [right[place] for _, place in pairs]
        for reply, remaining in ((old, before), (new, after)):
            if remaining:
                reply[name] = remaining
            else:
                reply.pop(name, None)
    if ("", "out_of_time") in gaps and recall_summary._LIMIT_OUT_OF_TIME in (old.get("limits") or ()):  # noqa: SLF001
        retained = [line for line in old["limits"] if line != recall_summary._LIMIT_OUT_OF_TIME]  # noqa: SLF001
        if retained or "limits" in new:
            old["limits"] = retained
        else:
            old.pop("limits", None)
    return old, new


def _one_fit(ours: Any, theirs: Any, known: list[str], kept: list[str], *, cut: bool, vocabulary: bool,
             basis: str = read_door.FIT_BASIS) -> bool:
    """Whether both wire replies are what one input became, ``cut`` in at least one of them. Without ``vocabulary``
    the input counts less its new vocabulary. ``basis`` names the digest of the input that has to be equal."""
    if not isinstance(ours, dict) or not isinstance(theirs, dict):
        return False
    if cut and not any(read_door.mark({"kind": read_door.FIT_CUT}) in side for side in (known, kept)):
        return False
    made = [next((mark for mark in side if mark.startswith(basis)), None) for side in (known, kept)]
    # What the connector added after the fit is no part of the witness, so it must be equal by itself.
    added = [{name: reply[name] for name in read_door.AFTER_THE_TOOL if name in reply} for reply in (ours, theirs)]
    ours, theirs = ({name: value for name, value in reply.items() if name not in read_door.AFTER_THE_TOOL} for reply in (ours, theirs))
    if (None in made or added[0] != added[1]
            or read_door.fit_result(ours) not in known or read_door.fit_result(theirs) not in kept):
        return False
    before, after = made if vocabulary else (mark.rpartition(":")[0] for mark in made)
    return before == after


def _waits_for_leads(mine: dict[str, Any], unquoted: dict[str, Any], its: dict[str, Any], *, rest: bool, titles: bool,
                     chosen: bool, observed: tuple[Window, Window] | None, cut: bool, beside: bool) -> list[str]:
    """The classes of a difference that only a worker with its titles can judge, or none. A cut hides what was left out, so there
    the two inputs have to be equal ``beside`` their leads. Otherwise the replies themselves have to be."""
    from . import read_door_leads, recall_summary

    changed = _differences(mine, its, observed=observed)
    if not changed or cut:
        return changed if beside else []
    pair = read_door_leads.left_open(*(reply if rest else recall_summary.expand(reply) for reply in (unquoted, its)),
                                     titles=titles, chosen=chosen)
    return changed if pair is not None and not _differences(*pair, observed=observed) else []


def _withheld_there(paths: Iterable[str], shown: Any, carried: Any, known: list[str], kept_back: dict[str, str]) -> bool:
    """Whether the engine shows a page or line that the worker's release removed."""
    def marked(kind: str, **what: Any) -> bool:
        return (mark := read_door.mark({"kind": kind, **what})) in known and mark not in kept_back

    if any(marked(read_door.WITHHELD, path=name) for name in paths):
        return True
    return read_door.shows_filtered(carried, shown, known) or any(
        mark in known and mark not in kept_back for mark in read_door.filtered(shown, carried))


def handed_back(worker: bytes, left: list[str] | None, kept_back: dict[str, str], *, rest: bool = False,
                independent: bool = False) -> Compared | None:
    """The verdict on a read that the door handed back because its release kept something back: None when the worker
    kept the same back."""
    alone = _alone(kept_back, left)
    if not alone:
        return None
    unavailable = _unavailable(Answer.read(worker, rest=rest))
    return unavailable if unavailable and not independent else Compared(
        ONLY_THE_DOOR, tuple(dict.fromkeys(alone)), independent_release=independent)


def notices(mine: Any, its: Any) -> str | None:
    """How two replies tell of failed saves differently, if they do, in the notice or in the block of a recall. Each
    process looks them up for itself, at its own moment and within its own time."""
    from .write_intake_recall import agree

    if not (isinstance(mine, dict) and isinstance(its, dict)) or (alike := agree(mine, its)):
        return None
    return NOTICE_UNKNOWN if alike is None else NOTICE_DIFFERED


def _lists_saves(reply: dict[str, Any]) -> tuple[Any, bool]:
    """Whether a recall could read its caller's saves, and whether it had room for their names."""
    block = reply.get(_SAVES) or {}
    return block.get("state"), bool(block.get("saves"))


def _besides_saves(mine: dict[str, Any], its: dict[str, Any], *, proved_fit: bool) -> tuple[
    dict[str, Any], dict[str, Any], dict[str, list[str]],
]:
    """Both recalls with a summary for the person that says nothing of their saves. It names the saves that the block lists,
    and only counts them beside a block with none. When nobody can say which of its words are about them, neither recall has
    the summary, and the excuse for that stands beside them."""
    from .write_intake_recall import without_saves

    if (bare := without_saves(mine, its)) is None:
        if proved_fit:
            mine, its = ({name: value for name, value in reply.items() if name != "user_summary"} for reply in (mine, its))
        return mine, its, {SUMMARY_UNKNOWN: ["$.reply.user_summary"]}
    mine, its = ({**reply, "user_summary": said} if "user_summary" in reply else reply
                 for reply, said in zip((mine, its), bare, strict=True))
    return mine, its, {}


def _without_vocabulary(mine: dict[str, Any], its: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Both recalls without their new vocabulary, and without their counts of characters when only one of them had it."""
    uneven = (_VOCABULARY in mine) != (_VOCABULARY in its)

    def bare(reply: dict[str, Any]) -> dict[str, Any]:
        return {name: bare(value) if name in ("budget", "diagnostics") and isinstance(value, dict) else value
                for name, value in reply.items() if name != _VOCABULARY and not (uneven and name in read_door.SIZES)}

    return bare(mine), bare(its)


def told_of_saves(worker: bytes, door: bytes | None, *, rest: bool = False) -> str | None:
    """``notices`` for two replies, over MCP or over ``rest``. Without one of the door's nobody knows."""
    if door is None:
        return NOTICE_UNKNOWN
    return notices(Answer.read(worker, rest=rest).result, Answer.read(door, rest=rest).result)


def compare(worker: bytes, door: bytes, marks: tuple[list[str], list[str]] | None = None,
            kept_back: dict[str, str] | None = None, *, recall: bool = False, rest: bool = False,
            release_paths: frozenset[str] | None = None,
            receipt_issues: tuple[str, ...] = (),
            lets_go: Callable[[str], bool] | None = None, observed: tuple[Window, Window] | None = None) -> Compared:
    """The judge's verdict on two replies to one request, a ``recall`` or a read, over MCP or over ``rest``.

    ``marks`` is what the two reads leave to record, or None when the worker cannot say. ``kept_back`` is what the
    door's filter took out of the engine's reply. It counts although it never left (``_alone``). What a notice, unknown
    marks or a change of the store make of it, ``settled`` says.

    An excuse takes the fields that it explains out of both replies. Its name is the verdict only when the rest is equal.

    A recall that the worker answered from an earlier map decides nothing when it differs (``WORKER_BEHIND``). Only a page
    that the door's own release check did not let go (``lets_go``), or that only the door kept back, counts at once.

    A typed worker gap can explain additional entries in its lane. The original packet needs a complete worker
    answer before it can count as a match. A shared gap excuses no difference.

    A cut to a size explains only a difference that remains (``_one_fit``): two equal replies need no reason. A worker
    without time for the new vocabulary leaves that part open, with its claim. One that could not write its own receipt
    says nothing of the engine's.
    """
    ours, theirs = (Answer.read(reply, rest=rest) for reply in (worker, door))
    known = None if marks is None else marks[0]
    alone = _alone(kept_back or {}, known)
    if release_paths is not None and (alone or _withheld_there(
        release_paths, theirs.result, ours.result, known or [], kept_back or {},
    )):
        return Compared("differs", tuple(dict.fromkeys((reply_judge.GOVERNANCE, *alone))),
                        independent_release=bool(alone))
    events_differ = json.dumps(ours.events) != json.dumps(theirs.events)
    extra_pages = (_beyond([event for _, event in theirs.events], [event for _, event in ours.events], None)
                   if events_differ else [])
    if unavailable := _unavailable(ours):
        if not events_differ:
            return unavailable
        # A busy worker gives no oracle for the result, but it does not explain another message.
        classes = (reply_judge.GOVERNANCE,) if extra_pages else ()
        return Compared("differs", (*classes, "$.events:order", _NOT_COMPARED + unavailable.verdict))
    mine, its = ours.result, theirs.result
    both = isinstance(mine, dict) and isinstance(its, dict)
    # Each process writes its rows in its own order.
    left, kept = (sorted(mark for mark in found if not mark.startswith(_NO_RECORD)) for found in marks or ([], []))
    cold, led, short, behind, unnamed = (both and read_door.mark({"kind": kind}) in left for kind in _REASONS)
    cut, short = short and recall, short and not recall
    left = [mark for mark in left if not mark.startswith(tuple(f"{kind}:" for kind in _REASONS))]
    saves: Any = None
    excused: dict[str, list[str]] = {}
    engine_marks = list((marks or ([], []))[1])
    unread = recall and read_door.mark({"kind": read_door.VOCABULARY_UNREAD}) in (known or ())
    one_fit = functools.partial(_one_fit, ours.result, theirs.result, known or [], engine_marks, vocabulary=not unread)
    warming = []
    if unread and both:
        warming.append(f"$.reply.{_VOCABULARY}")
        mine, its = _without_vocabulary(mine, its)
        left, kept = ([mark for mark in side if not mark.startswith(_VOCABULARY_MARKS)] for side in (left, kept))
    if (notice := notices(mine, its)) is not None:
        saves = its.get(_SAVES)
        if _lists_saves(mine) != _lists_saves(its):
            mine, its, excused = _besides_saves(mine, its, proved_fit=not recall or one_fit(cut=False))
        mine, its = ({name: value for name, value in reply.items() if name not in (NOTICE_KEY, _SAVES)} for reply in (mine, its))
    receipts = [isinstance(side.result, dict) and bool(side.result.get("served_context_id")) for side in (ours, theirs)]
    apart = []
    if recall and both and read_door.RECEIPT_UNWRITTEN in (known or ()):
        apart.append(_NOT_COMPARED + "served_context")
        if not receipts[0]:
            from . import served_context

            mine, its = map(served_context.without_receipt, (mine, its))
            receipts[1] = False
    unproved = []
    if recall and (cut or led) and release_paths is None:
        unproved = [name for name in _beyond(theirs.result, ours.result, known)
                    if lets_go is None or not lets_go(name)]
    if _uncounted(mine, its):
        warming.append("$.reply.cited_by")
        mine, its = ({name: value for name, value in reply.items() if name != "cited_by"} for reply in (mine, its))
    if _unlisted(mine, its):
        warming.append("$.reply.skill.files")
        mine, its = ({**reply, "skill": {name: value for name, value in reply["skill"].items() if name not in _FILES}}
                     for reply in (mine, its))
    if not recall and not short and (uncounted := _without_counts(mine, its)) is not None:
        warming.append("$.reply.hits[].cited_by")
        mine, its = uncounted
    if unnamed and not recall and "referents" not in mine and "referents" in its:
        warming.append("$.reply.referents")
        its = {name: value for name, value in its.items() if name != "referents"}
    if warming:
        excused[WORKER_WARMING] = warming

    logs, (left, kept) = _log_differences((left, kept), cut=short)
    if short:
        mine, its = _search_cut(mine, its)
        excused[WORKER_CUT] = []
    elif cut:
        worker_gaps = _gaps(ours.result, known or [])
        engine_gaps = {block for block, _ in _gaps(theirs.result, engine_marks)}
        gaps = {(block, reason) for block, reason in worker_gaps
                if not engine_gaps or block and block not in engine_gaps and "" not in engine_gaps}
        if gaps:
            mine, its = _recall_cut(mine, its, gaps)
        excused[WORKER_CUT] = []
    unquoted = mine
    if cold and recall:
        quoted, quotes = _quoted(mine, its)
        if quotes:
            # Only a warm read of this same packet can verify the quoted lines.
            mine = (_with_quote_cost if rest else _with_detailed_quote_cost)(mine, quoted)
            excused.setdefault(WORKER_WARMING, []).extend(quotes)
    elif cold:
        mine, titles = _possible_titles(mine, its)
        if titles:
            excused[read_door.COLD_TITLES] = titles

    shown = {**its, _SAVES: saves} if saves is not None else its
    beyond = [*unproved, *_beyond(shown, ours.result, known)]
    if recall and one_fit(cut=True) and _differences(mine, its, observed=observed):
        # The same released input went through the same fitter. The save notices of each reader left it another room.
        excused[TOLD_APART] = ["$.reply:fit"]
        mine, observed = its, observed and (observed[1], observed[1])
    waits = [] if not (recall and both and (cold or led)) else _waits_for_leads(
        mine, unquoted, its, rest=rest, titles=cold, chosen=led, observed=observed,
        cut=any(read_door.mark({"kind": read_door.FIT_CUT}) in side for side in (known or [], engine_marks)),
        beside=one_fit(cut=True, basis=read_door.FIT_BESIDE))
    if waits:
        # No excuse: a worker with its titles judges this pair.
        excused.setdefault(WORKER_WARMING, []).extend(waits)
        mine, observed = its, observed and (observed[1], observed[1])
    found = [*_differences(mine, its, left, kept, observed=observed), *logs]
    if recall and receipts[0] != receipts[1]:
        found.append("$.reply.served_context_id:missing")
    found.extend(receipt_issues)
    if recall and not cut and any(mark.startswith(read_door.RECALL_GAPS) for mark in engine_marks):
        found.extend((reply_judge.TRUTH, "$.reply:incomplete"))
    if not recall and not short and _reordered(mine, its):
        found.append("$.reply:order")
    if ours.refused != theirs.refused:
        found.append(f"$.refused.{ours.refused}:{'missing' if theirs.refused is None else 'value'}")
    elif not reply_judge.same(ours.around, theirs.around):
        # A field of the protocol cannot borrow the volatility of a field in the tool's own result.
        found += _differences(ours.around, theirs.around) or ["$.envelope:value"]
        beyond.extend(_beyond(theirs.around, ours.around, known))
    if events_differ:
        found.append("$.events:order")
        beyond.extend(extra_pages)
    leaked = (cut or short or waits) and _withheld_there(
        reply_judge.only_named(theirs.result, {}), theirs.result, ours.result, known or [], kept_back or {})
    harmless = not alone and not leaked and all(map(lets_go or (lambda _name: False), beyond))
    if behind and recall and (found or beyond) and harmless and not receipt_issues:
        return Compared(WORKER_BEHIND, tuple(dict.fromkeys([*found, *excused, *apart])), notice)
    if waits and not found and harmless:
        # The engine may name another lead here, which its own release let go.
        return Compared(WORKER_WARMING, tuple(dict.fromkeys(
            [*(cls for classes in excused.values() for cls in classes), *apart])), notice)
    if classes := [*([reply_judge.GOVERNANCE] if beyond or alone or leaked else ()), *found, *alone]:
        return Compared("differs", tuple(dict.fromkeys([*classes, *excused, *([WORKER_CUT] if cut else ()), *apart])), notice,
                        let_go=bool(beyond) and harmless)
    explained = [cls for classes in excused.values() for cls in classes]
    verdict = TITLES_UNKNOWN if read_door.COLD_TITLES in excused else next(iter(excused), "same")
    return Compared(verdict, tuple(dict.fromkeys([*explained, *apart])), notice)


def settled(compared: Compared, *, moved: bool, marked: bool, again: bool, at_once: bool = True) -> Compared:
    """What one read counts as: whether the store ``moved`` between the two reads, whether what both leave to record was
    compared (``marked``), and whether both processes were asked for this ``again``.

    A difference that something else explains is no comparison, unless the caller may not see what the engine sent. After a
    change of the store both read once more, also when the worker's map was an earlier one. Two notices of failed saves that
    differ are a difference once both were asked twice, whatever else explains the rest of the reply. Beside another
    difference nobody is asked again: that one counts by itself. A process that had no time to count or to name the saves is
    no comparison, however often, and neither is a summary that nobody could compare beside such saves (``SUMMARY_UNKNOWN``).
    Unknown marks explain no difference: they only keep equal replies from counting as equal.

    A page that the caller may not see counts ``at_once`` in a reply that somebody got and in a second read. The first
    read of a shadow waits for a second one beside a change: the page may have been saved or closed between the two.
    """
    verdict, classes, notice = compared.verdict, compared.classes, compared.notice
    missing = () if marked else (_NOT_COMPARED + "marks",)
    if notice == NOTICE_UNKNOWN or notice and not again:
        missing += (_NOT_COMPARED + NOTICE_KEY,)
    if reply_judge.GOVERNANCE in classes:
        if not at_once and moved and not compared.independent_release:
            return Compared(STORE_MOVED, classes)
        return Compared(verdict, (*classes, *missing), notice, compared.let_go)
    if verdict not in (*JUDGED, WORKER_BEHIND) and notice is None:
        return compared
    # The row says that the worker's map was an earlier one, whatever else explains the difference, too.
    told = (*classes, WORKER_BEHIND) if verdict == WORKER_BEHIND else classes
    if moved and (notice or verdict in ("differs", WORKER_BEHIND)):
        return Compared(STORE_MOVED, told)
    if notice and verdict != "differs" and (notice == NOTICE_UNKNOWN or not again):
        return Compared(verdict if (verdict, notice) == (SUMMARY_UNKNOWN, NOTICE_UNKNOWN) else notice, told)
    if notice == NOTICE_DIFFERED and again:
        # The name of an excuse stands for the classes that it explains.
        verdict, classes = "differs", (NOTICE, *(classes if verdict in JUDGED else (verdict,)))
    if verdict == "differs":
        classes = (*classes, *missing)
    return Compared(MARKS_UNKNOWN if verdict == "same" and not marked else verdict, classes)


def worth_repeating(compared: Compared) -> bool:
    """Whether the row keeps its request, so that somebody can look into a difference."""
    return any(not cls.startswith(_NOT_COMPARED) for cls in compared.classes)


def asks_again(compared: Compared) -> bool:
    """Whether a second read decides, so that what lay between the first two no longer explains anything."""
    return compared.verdict in _ASKED_AGAIN


@dataclass(frozen=True)
class WorkerReply:
    """What the ingress says once the worker answered: how that went, the reads no door saw, and the reply."""

    status: int | None
    whole: bool
    size: int
    ms: float
    ended: float
    unasked: list[tuple[str, str, int]]
    body: bytes


async def received(
    receive: Callable[[], Awaitable[dict[str, Any]]], length: int,
) -> tuple[bytes, Callable[[], Awaitable[WorkerReply | None]]]:
    """The request's own body, which is the first ``length`` bytes of a copy, and a wait for what follows it: None when
    the ingress went away."""
    held, more = bytearray(), True

    async def step() -> None:
        nonlocal more
        message = await receive()
        held.extend(message.get("body", b""))
        more = message["type"] == "http.request" and message.get("more_body", False)

    while len(held) < length and more:
        await step()
    body = bytes(held[:length])
    del held[:length]

    async def rest() -> WorkerReply | None:
        while more:
            await step()
        head, _, reply = bytes(held).partition(b"\n")
        try:
            said = json.loads(head)
            return WorkerReply(said["status"], said["whole"], said["size"], said["ms"], said["ended"],
                               [tuple(told) for told in said["unasked"]], reply)
        except (ValueError, KeyError, TypeError):
            return None

    return body, rest


def asked(scope: dict[str, Any], body: bytes) -> dict[str, Any]:
    """The arguments of one shadowed request, without the key of its session: the body still has that, because the
    application takes it out of its own copy."""
    from .governance.authorization_transport import MCP_CREDENTIAL_PARAMETER

    try:
        call = json.loads(body)
        found = call["params"].get("arguments") if scope["path"] == "/mcp" else call
    except (ValueError, KeyError, AttributeError, TypeError):
        return {}
    if not isinstance(found, dict):
        return {}
    return {name: value for name, value in found.items() if name != MCP_CREDENTIAL_PARAMETER}


def moment(root: Path) -> tuple[Any, ...]:
    """What the files are now that decide a reply: the store's, the person's settings with the level, and the rules of
    what each caller may see. Equal before and after two reads when none of them changed between the two."""
    from . import (
        access,
        deferred_index,
        mode,
        prominence_preferences,
        reporting_detail,
        state_paths,
        time_zone_setting,
    )
    from .collection_store import connection
    from .governance import connector_boundary, policy

    stores = (connection.store_path(root), deferred_index.store_path(root))
    files = [file for path in stores for file in (path, path.with_name(f"{path.name}-wal"))]
    files += [mode.config_path(), access.access_config_path(root)]
    # Each person's own settings, the level first. A save replaces a file there, so the folder's time tells of it.
    saved, state = (prominence_preferences, reporting_detail, time_zone_setting), state_paths.vault_state_dir(root)
    files += [state / setting._DIRECTORY for setting in saved]  # noqa: SLF001 - the folder that each setting is kept in
    stamps: tuple[Any, ...] = ()
    with contextlib.suppress(OSError, ValueError, policy.OpError):
        # What a connector may show at most: the time and the size of each file that says so.
        stamps = connector_boundary.release_stamp(root)[1:]
        governance = policy.governance_root(root)
        # A folder's own time tells of a rule that is gone.
        files += [governance / kind for kind in policy._DOCUMENT_KINDS]  # noqa: SLF001 - the folders that a policy is read from
        files += [path for _, path in policy._iter_policy_files(governance)]  # noqa: SLF001 - as above
    found = []
    for file in files:
        with contextlib.suppress(OSError):
            seen = os.stat(file)
            found.append((file.name, seen.st_mtime_ns, seen.st_size))
    return (*found, *(("connector", stamp[0], stamp[2]) for stamp in stamps if stamp))


def moved(before: tuple[Any, ...], after: tuple[Any, ...], worker: WorkerReply | None) -> bool:
    """Whether a commit, or a change of a setting or a rule, may lie between the two reads. ``before`` and ``after`` are
    the moments around the door's own. The worker's may have begun a little earlier, so a change since it was asked counts
    too."""
    if before != after:
        return True
    if worker is None:
        return False
    asked_at = time.time() - (time.monotonic() - worker.ended) - worker.ms / 1000 - _FILE_TICK_SECONDS
    return any(at >= asked_at * 1e9 for _, at, _ in before)


# -- what became of them ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tally:
    """Reads that leave no row, because no door saw them or because nothing shows that the owner asked."""

    command: str
    reason: str
    count: int = 1
    canary: bool = False


@dataclass(frozen=True)
class Read:
    """One read of the owner's, as its row says it."""

    command: str
    copy: str | None = None
    reason: str | None = None
    compared: Compared | None = None
    canary: bool = False
    moved: bool = False
    request: str | None = None
    input: str | None = None
    worker_ms: float | None = None
    door_ms: float | None = None
    timings: dict[str, float] | None = None


#: What somebody said and whom they asked about. The call ledger keeps only the length of a conversation and of people,
#: because even a digest of a short text lets a reader of the file try guesses. Here the turn and speakers count as well.
# nosemgrep: ep-word-set -- argument names that the tool schemas fix, not vocabulary.
_ONLY_LENGTH = call_ledger._LENGTH_ONLY_ARG_NAMES | {"turn", "speakers"}  # noqa: SLF001
#: The number of the rule by which ``named`` cuts a request. A rule that cuts more gets the next one, and the rows of an
#: earlier rule lose their requests.
_RULE = 1
# nosemgrep: ep-word-set -- the members of a condition that hold no value, which the grammar of the record queries fixes.
_CONDITION = frozenset({"field", "column", "op"})


def _length(value: Any) -> dict[str, int]:
    return {"bytes": len(json.dumps(value, ensure_ascii=False, default=str).encode("utf-8", "surrogatepass"))}


def _of_what_was_said(name: Any) -> bool:
    """Whether an argument or a filter's field holds it: ``speakers``, ``page.speakers``, ``page.frontmatter:/speakers``."""
    parts = str(name).casefold().replace(":", ".").replace("/", ".").split(".")
    return not _ONLY_LENGTH.isdisjoint(parts)


def _without_what_was_said(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip()[:1] in ("{", "["):
        # A client may send an object as its text.
        with contextlib.suppress(ValueError, RecursionError):
            return _without_what_was_said(json.loads(value))
    if isinstance(value, dict):
        # A condition on records names its field beside the value.
        cut = _of_what_was_said(value.get("field")) or _of_what_was_said(value.get("column"))
        return {name: _length(one) if _of_what_was_said(name) or cut and name not in _CONDITION
                else _without_what_was_said(one) for name, one in value.items()}
    return [_without_what_was_said(one) for one in value] if isinstance(value, list) else value


def named(command: str, arguments: dict[str, Any]) -> tuple[str | None, str | None]:
    """What a request asked for, and a digest that tells equal requests. Neither holds what was said in a conversation or
    anything that looks like a credential.

    A service whose owner turned the query log off keeps only the digest, and one that logs no private content neither."""
    from . import query_log
    from .governance import scrubber
    from .privacy_log import content_private_logging_enabled

    if content_private_logging_enabled():
        return None, None
    kept, _ = scrubber.scrub_value(_without_what_was_said(arguments))
    text = json.dumps([command, kept], sort_keys=True, ensure_ascii=False, default=str)
    return None if query_log._disabled() else text, hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _outcome(compared: Compared | None, reason: str | None) -> tuple[str | None, str | None, bool, bool]:
    """Record completeness once per request, before the store separates its classes into tallies."""
    if compared is None:
        return None, None, False, False
    verdict, classes = compared.verdict, compared.classes
    whole = (reason in (None, SAMPLED) and verdict in ("same", "differs")
             and not any(cls.startswith(_NOT_COMPARED) or cls in _EXCUSES for cls in classes))
    return verdict, json.dumps(classes) if classes else None, bool(forbidding(verdict, classes)), whole


class Shadow:
    """The store of one vault's shadowed reads. Only the vault's door writes it."""

    def __init__(self, root: Path) -> None:
        self.path = state_paths.vault_state_dir(root) / SIDECAR_NAME
        sidecar_store.ensure_sidecar_parent(self.path)
        # Private from its first byte: sqlite opens the file that is there.
        os.close(os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600))
        self._lock = threading.Lock()
        self._summary: dict[str, Any] | None = None
        self._handed_back: list[dict[str, Any]] | None = None
        self._connection = sqlite3.connect(self.path, timeout=5, check_same_thread=False)
        self._connection.execute("PRAGMA journal_mode=WAL")
        # A power cut may cost the last rows; a read's comparison never waits for the disk.
        self._connection.execute("PRAGMA synchronous=NORMAL")
        # A row that goes leaves nothing in the file.
        self._connection.execute("PRAGMA secure_delete=ON")
        with self._connection:
            for statement in _SCHEMA:
                self._connection.execute(statement)
            columns = {row[1] for row in self._connection.execute("PRAGMA table_info(reads)")}
            for name, kind in (("judge", "INTEGER DEFAULT 0"), ("retry_of", "TEXT"), ("whole", "INTEGER DEFAULT 0"),
                               ("first_verdict", "TEXT"), ("first_classes", "TEXT")):
                if name not in columns:
                    self._connection.execute(f"ALTER TABLE reads ADD COLUMN {name} {kind}")
        self._forget_old_requests()

    def _forget_old_requests(self) -> None:
        """Take the requests out of the rows of a release that kept them as they came, or cut less out of them.

        The file's own mark (``user_version``) names the rule by which all of this was last done. It is set as the last
        step, so a file whose process ended half-way is done again by the next one. The new column is no such mark: it
        stands as soon as it is added, and the rows that are gone from the table can still stand in the file then."""
        if "cut" not in {column[1] for column in self._connection.execute("PRAGMA table_info(reads)")}:
            self._connection.execute("ALTER TABLE reads ADD COLUMN cut INTEGER")
        older = self._connection.execute("SELECT 1 FROM reads WHERE coalesce(cut, 0) < ? LIMIT 1", (_RULE,)).fetchone()
        if older is None and self._connection.execute("PRAGMA user_version").fetchone()[0] == _RULE:
            return
        with self._connection:
            self._connection.execute("UPDATE reads SET request = NULL, input = NULL WHERE coalesce(cut, 0) < ?", (_RULE,))
        # A row that an earlier release deleted still stands in the free parts of the file, so the file is written anew.
        self._connection.execute("VACUUM")
        # The old pages also stand in the log beside the file.
        if self._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            return  # somebody reads the store: the next start tries again
        with self._connection:
            self._connection.execute("UPDATE reads SET cut = ? WHERE coalesce(cut, 0) < ?", (_RULE, _RULE))
        self._connection.execute(f"PRAGMA user_version = {_RULE}")

    def close(self) -> None:
        self._connection.close()

    def keep(self, reads: list[Read], tallies: list[Tally], *, retry_of: str | None = None,
             decision: Compared | None = None) -> None:
        """A retry supplies evidence for the original request. It earns no count, input or timing of its own, unless this
        release and this rule hold no row of that request: an upgrade lay between the two reads. Its answer is then the
        only one that they can count."""
        now = time.time()
        if retry_of is not None and self.compared(retry_of, judged=False) is None:
            retry_of = None
        rows = [(
            now, __version__, read.command, read.copy, read.canary, read.reason, read.moved,
            read.request, read.input, read.worker_ms, read.door_ms,
            None if read.timings is None else json.dumps(read.timings), _RULE, JUDGE, retry_of,
            *_outcome(read.compared, read.reason),
        ) for read in reads]
        with self._lock, self._connection:
            if retry_of is not None and decision is not None:
                # Only a full match against the original packet can complete an incomplete comparison.
                # A fault on a new packet blocks the switch without giving the first packet comparison credit.
                self._connection.execute(
                    "UPDATE reads SET first_verdict = verdict, first_classes = classes,"
                    " verdict = ?, classes = ?, blocks = ?, whole = ? AND (whole OR ?)"
                    " WHERE copy = ? AND retry_of IS NULL AND judge = ? AND release = ? AND first_verdict IS NULL",
                    (*_outcome(decision, None), decision.verdict == "same", retry_of, JUDGE, __version__))
            self._connection.executemany(
                "INSERT INTO reads (at, release, command, copy, canary, reason, moved, request, input,"
                " worker_ms, door_ms, timings, cut, judge, retry_of, verdict, classes, blocks, whole)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            self._connection.executemany(
                "INSERT INTO judged_tallies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT DO UPDATE SET count = count + excluded.count, since = MIN(since, excluded.since)",
                [*((JUDGE, __version__, tally.command, tally.canary, tally.reason, "", False, "", now, tally.count)
                   for tally in tallies), *self._too_old()])
            self._summary = self._handed_back = None

    def _too_old(self) -> list[tuple[Any, ...]]:
        """Delete the rows past the two limits, keeping one count per original request under its own judge."""
        counted = []
        for blocks, limit in ((False, KEPT_ROWS), (True, KEPT_BLOCKING)):
            old = self._connection.execute(
                "SELECT id, judge, release, command, canary, reason, verdict, whole, at, classes, retry_of"
                " FROM reads WHERE blocks = ? ORDER BY id DESC LIMIT -1 OFFSET ?", (blocks, limit)).fetchall()
            for _, judge, release, command, canary, reason, verdict, whole, at, classes, retry in old:
                if retry is None:
                    counted += [(judge, release, command, canary, reason or "", verdict or "", whole, cls, at, 1)
                                for cls in ("", *json.loads(classes or "[]"))]
            self._connection.executemany("DELETE FROM reads WHERE id = ?", [row[:1] for row in old])
        return counted

    def compared(self, copy: str, *, judged: bool = True) -> Compared | None:
        """What the row of this copy says, if there is one. Unless ``judged``, also a row without a comparison."""
        with self._lock:
            row = self._connection.execute(
                "SELECT verdict, classes FROM reads WHERE copy = ? AND judge = ? AND release = ? AND retry_of IS NULL",
                (copy, JUDGE, __version__)).fetchone()
        return None if row is None or judged and row[0] is None else Compared(row[0] or "", tuple(json.loads(row[1] or "[]")))

    def withdrawn(self) -> dict[str, dict[str, Any]]:
        """The commands that a door gave back to the worker: where a served reply was wrong, and since when. One that
        another ``release`` gave back names it, as long as no release served that command again since. Whoever cannot
        read this knows of no command that the engine may answer."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT release, command, since, classes FROM withdrawn ORDER BY rowid").fetchall()
        own: dict[str, dict[str, Any] | None] = {}
        last: dict[str, dict[str, Any] | None] = {}
        for release, command, since, classes in rows:
            classes = json.loads(classes)
            gone = None if classes is None else {"classes": classes, "since": since}
            last[command] = gone if gone is None or release == __version__ else {**gone, "release": release}
            if release == __version__:
                own[command] = gone
        found = {command: own.get(command) or gone for command, gone in sorted(last.items())}
        return {command: gone for command, gone in found.items() if gone is not None}

    def withdraw(self, command: str, since: str, classes: list[str]) -> None:
        self._decide("INSERT OR REPLACE INTO withdrawn (release, command, since, classes) VALUES (?, ?, ?, ?)",
                     (__version__, command, since, json.dumps(classes)))

    def serve_again(self, command: str) -> None:
        """Also for the releases to come. The release that gave the command back keeps its own row: it is wrong still."""
        self._decide("INSERT OR REPLACE INTO withdrawn (release, command, since, classes) VALUES (?, ?, ?, 'null')",
                     (__version__, command, datetime.now(UTC).isoformat(timespec="seconds")))

    def _decide(self, statement: str, values: tuple[str, ...]) -> None:
        """Write what the next door has to know. A power cut must not take this one, so it waits for the disk."""
        with self._lock:
            self._connection.execute("PRAGMA synchronous=FULL")
            try:
                with self._connection:
                    self._connection.execute(statement, values)
            finally:
                self._connection.execute("PRAGMA synchronous=NORMAL")

    def summary(self) -> dict[str, Any]:
        """For each command: how many of the owner's reads the engine would have answered, why it handed back the
        others, how its answers compare, and what still forbids a switch. ``this_release`` counts only what the running
        release did, and ``canary`` the reads of the service's own canary, which are in no other count. A request that
        no door looked at counts as the owner's once the worker let its caller in: nobody asked it who that was."""
        with self._lock:
            if self._summary is None:
                commands = [name for (name,) in self._connection.execute(
                    "SELECT command FROM reads WHERE judge = ? AND retry_of IS NULL"
                    " UNION SELECT command FROM judged_tallies WHERE judge = ? ORDER BY command", (JUDGE, JUDGE))]
                self._summary = {
                    command: {
                        **self._of("the owner", "command = ? AND NOT canary", command),
                        "this_release": self._of(
                            "the owner", "command = ? AND NOT canary AND release = ?", command, __version__),
                        "canary": self._of("the canary", "command = ? AND canary", command)}
                    for command in commands}
            return self._summary

    def against(self, command: str) -> list[str]:
        """What forbids, by the reads of the running release, that the engine answers ``command``."""
        return self._this_release(command)["blocks_a_switch"]

    def against_return(self, command: str) -> list[str]:
        """What forbids that a withdrawn command is served again with nobody looking: also a read that may have shown a
        page too many and that no second read confirmed."""
        found = self._this_release(command)
        undecided = f"{reply_judge.GOVERNANCE} differences that no second read confirmed: {found['undecided']}"
        return [*found["blocks_a_switch"], *([undecided] if found["undecided"] else [])]

    def _this_release(self, command: str) -> dict[str, Any]:
        found = self.summary().get(command)
        if found is not None:
            return found["this_release"]
        with self._lock:
            return self._of("the owner", "command = ? AND NOT canary AND release = ?", command, __version__)

    def handed_back(self) -> list[dict[str, Any]]:
        """The owner's reads that the running release handed back in shadow, by command and reason, the most costly
        first. Only a kept row has a time, so a line without one says None."""
        with self._lock:
            if self._handed_back is None:
                self._handed_back = read_door.most_costly_first(
                    {"command": command, "reason": reason, "switch": "shadow", "count": count, "timed": timed,
                     "mean_worker_ms": None if mean is None else round(mean, 1)}
                    for command, reason, count, timed, mean in self._connection.execute(
                        "SELECT command, reason, SUM(count), SUM(timed), SUM(ms) / SUM(timed) FROM ("
                        "SELECT command, reason, 1 AS count, worker_ms IS NOT NULL AS timed, worker_ms AS ms FROM reads"
                        " WHERE reason IS NOT NULL AND NOT canary AND release = :release AND judge = :judge AND retry_of IS NULL"
                        " UNION ALL SELECT command, reason, count, 0, NULL FROM judged_tallies"
                        " WHERE reason != '' AND class = '' AND NOT canary AND release = :release AND judge = :judge"
                        ") GROUP BY command, reason", {"release": __version__, "judge": JUDGE})
                    if reason not in (*read_door.OUTSIDE, SAMPLED) and not reason.startswith(read_door.MISSED_SAMPLE))
            return self._handed_back

    def _of(self, reader: str, chosen: str, *values: str) -> dict[str, Any]:
        def rows(what: str, more: str = "", table: str = "reads") -> list[tuple[Any, ...]]:
            original = "AND retry_of IS NULL" if table == "reads" else ""
            return self._connection.execute(
                f"SELECT {what} FROM {table} WHERE judge = ? {original} AND {chosen} {more}", (JUDGE, *values)).fetchall()

        ended: Counter[str] = Counter()
        verdicts: Counter[str] = Counter()
        uncompared: Counter[str] = Counter()
        classes: dict[str, Counter[str]] = defaultdict(Counter)
        parts: Counter[str] = Counter()  # what a judged recall held that its caller is told once
        counted_rows = (
            (reason or "", verdict or "", whole, cls, count)
            for reason, verdict, whole, found, count in rows(
                "reason, verdict, whole, classes, COUNT(*)", "GROUP BY reason, verdict, whole, classes")
            for cls in ("", *json.loads(found or "[]")))
        older = rows("reason, verdict, whole, class, count", table="judged_tallies")
        for reason, verdict, whole, cls, count in (*counted_rows, *older):
            if cls:
                if cls.startswith(_NOT_COMPARED):
                    parts[cls.removeprefix(_NOT_COMPARED)] += count * (verdict in JUDGED)
                else:
                    classes[verdict][cls] += count
                continue
            ended[SAMPLED if reason.startswith(read_door.MISSED_SAMPLE) else reason] += count
            if reason in read_door.OUTSIDE:
                continue
            if verdict == "same" and not whole:
                verdict = "partial"
            answer = not reason or reason == SAMPLED or reason.startswith(read_door.MISSED_SAMPLE)
            # A cold title stands apart: Python's own table has proved the answer since.
            if answer and not whole and verdict != read_door.COLD_TITLES:
                uncompared[verdict or reason or "unknown"] += count
            if verdict:
                verdicts[verdict] += count
        outside = {reason: ended.pop(reason) for reason in read_door.OUTSIDE if reason in ended}
        answered, sampled = ended.pop("", 0), ended.pop(SAMPLED, 0)
        reads = answered + sum(ended.values())
        answers = answered + sampled
        cold = verdicts[read_door.COLD_TITLES]
        judged = answers - uncompared.total() - cold
        told = verdicts["same"] + verdicts["differs"]  # a difference counts also where another part went unchecked
        ((first, inputs),) = rows("MIN(at), COUNT(DISTINCT CASE WHEN whole THEN input END)")
        ((counted,),) = rows("MIN(since)", table="judged_tallies")
        since = min((at for at in (first, counted) if at is not None), default=None)
        found = {cls for verdict in ("differs", ONLY_THE_DOOR) for cls in forbidding(verdict, classes[verdict])}
        kinds = [cls for cls in (*reply_judge.BLOCKING, NOTICE) if cls in found]
        others = sorted(found.difference(kinds))
        why = ", ".join(f"{verdict} {count}" for verdict, count in sorted(uncompared.items(), key=lambda item: (-item[1], item[0])))
        # A page too many beside a change waits for a second read. Where none confirmed it, nothing here forbids a switch,
        # so a person has to look at those reads first.
        undecided = sum(seen[reply_judge.GOVERNANCE] for verdict, seen in classes.items() if verdict not in JUDGED)
        more = []
        if verdicts["same"] * 1000 < told * EQUAL_IN_A_THOUSAND:
            more.append(f"equal replies: {verdicts['same']} of {told}, and a switch needs {EQUAL_IN_A_THOUSAND / 10}%")
        if judged < ENOUGH_READS:
            more.append(f"not known yet: {judged} of the {ENOUGH_READS} comparisons that a switch needs")
        if inputs < ENOUGH_REQUESTS:
            more.append(f"not known yet: {inputs} of the {ENOUGH_REQUESTS} different requests that a switch needs")
        if uncompared.total() * 100 > answers * NOT_COMPARED_IN_A_HUNDRED:
            more.append(f"too_many_not_compared: {uncompared.total()} of the {answers} answers of the engine ({why})")
        said = [*(f"{kind} differences" for kind in kinds),
                *([f"classes of differences that nobody has explained: {len(others)}"] if others else []), *more]
        read = [f"the engine would have answered {answered} of {reads} reads by {reader}"] if reads or not sampled else []
        if sampled:
            read.append(f"the door selected {sampled} served reads for comparison")
        # A sample holds only replies that the door served, so its reads would show the waits too short.
        # Copies share one place in the door. The caller of a page read or a records query never waits for that one.
        timed = rows("reason IS NULL, worker_ms, door_ms, timings",
                     f"AND worker_ms IS NOT NULL AND door_ms IS NOT NULL AND reason IS NOT '{SAMPLED}'"
                     + ("" if values[0] in read_door.BUDGETS_MS else " AND reason IS NOT 'slots'")
                     + f" ORDER BY id DESC LIMIT {_TIMED_ROWS}")
        return {
            "summary": (
                f"{'; '.join(read)}; "
                f"{verdicts['same']} of {judged} full comparisons are equal"
                f"; {uncompared.total()} of {answers} answers were not wholly compared" + (f" ({why})" if why else "")
                + (f"; in {undecided} of them the engine may have sent what the caller may not see"
                   f" ({reply_judge.GOVERNANCE}), and no second read confirmed it: look at them before a switch"
                   if undecided else "")
                + (f"; what forbids a switch: {'; '.join(said)}" if said else "; nothing here forbids a switch")),
            "since": None if since is None else datetime.fromtimestamp(since, UTC).isoformat(timespec="seconds"),
            "reads": reads,
            "answered": _part(answered, reads),
            "handed_back": {str(reason): _part(count, reads) for reason, count in ended.most_common()},
            # Of those handed back: how often the engine sent what only this door kept back. Each forbids a switch.
            ONLY_THE_DOOR: verdicts[ONLY_THE_DOOR],
            "not_an_owners_read": outside,
            # Include every selected reply, even if it was lost before the worker could answer.
            "sampled": sampled,
            "compared": judged,
            "judge": JUDGE,
            # What the engine answered in shadow or as a sample.
            "answers": answers,
            "not_wholly_compared": _share(uncompared.total(), answers),
            "same": _share(verdicts["same"], told),
            "differs": _share(verdicts["differs"], told),
            read_door.COLD_TITLES: {"count": cold},
            "not_compared": {verdict: count for verdict, count in sorted(verdicts.items()) if verdict not in JUDGED},
            # In how many of the compared recalls nobody compared this part.
            "parts_not_compared": {part: count for part, count in parts.most_common() if count},
            "classes": {verdict: dict(seen.most_common()) for verdict, seen in sorted(classes.items()) if seen},
            # Every reason that forbids a switch: the blocking classes, each class that nobody has explained, too small a
            # share of equal replies, too few comparisons or different requests to say, and too many reads that could not
            # be compared.
            "blocks_a_switch": [*kinds, *others, *more],
            # The reads with a ``governance`` difference that no second read confirmed: a person looks at them.
            "undecided": undecided,
            # From here on only the rows that are still kept: a dropped row can only lower the number of requests.
            "distinct_inputs": inputs,
            "ms": self._times(rows(
                "worker_ms, door_ms, timings",
                f"AND (reason IS NULL OR reason = '{SAMPLED}') ORDER BY id DESC LIMIT {_TIMED_ROWS}")),
            "if_on_ms": self._waits(values[0], timed),
            # How many of the same reads would have run out of the time that a caller of this command gets. Such a read
            # may also begin a rest, and the worker answers the reads that come during it.
            "late_if_on": _part(sum(
                least > read_door.budget_ms(values[0]) for *_, least in _timed(values[0], timed)), len(timed)),
        }

    @staticmethod
    def _times(rows: list[tuple[Any, ...]]) -> dict[str, dict[str, float]]:
        """What the last answered reads took: the worker's whole reply, the door's, and the door's by phase."""
        found: dict[str, list[float]] = defaultdict(list)
        for worker_ms, door_ms, timings in rows:
            for phase, ms in {"worker": worker_ms, "door": door_ms, **json.loads(timings or "{}")}.items():
                if ms is not None:
                    found[phase].append(ms)
        return {phase: _shares(values) for phase, values in found.items()}

    @staticmethod
    def _waits(command: str, rows: list[tuple[Any, ...]]) -> dict[str, Any]:
        """What a caller waits now, and would wait at most for the last reads if the door were asked first, for each budget
        that it could get. A copy has a longer budget than a caller. So it counts as served only if its engine answered in
        what the caller's budget leaves the engine, and the door ended within the whole. Any other read takes the longest
        wait for the door that it can cost, and then the worker's whole time. A copy writes no receipt, so no number holds
        that time."""
        from .read_door_serve import kept_ms

        if not rows:
            return {}
        reads, own = _timed(command, rows), read_door.budget_ms(command)
        silence = read_door.silence_ms(command) + read_door.SEND_MS
        means = ("the most that a caller would wait with the command on, for each time limit, but for the time to write the "
                 f"receipt, because a copy writes none. The limit of this command in this release is {own} ms. The engine "
                 f"gets {kept_ms(command)} ms less than the limit, and a read that is late for it also waits for the worker")
        return {"means": means, "worker": _shares([worker_ms for _, worker_ms, _, _ in reads])} | {
            f"budget_{budget}": _shares([
                door_ms if served and least <= budget else min(door_ms, budget + silence) + worker_ms
                for served, worker_ms, door_ms, least in reads]) for budget in sorted({*_BUDGETS_MS, own})}


def _timed(command: str, rows: list[tuple[Any, ...]]) -> list[tuple[bool, float, float, float]]:
    """Each read as whether the door served it, the worker's time, the door's, and the smallest budget that it needed. One
    that was served needs what the door keeps from the engine as well (``read_door_serve._ask``)."""
    from .read_door_serve import kept_ms

    kept, reads = kept_ms(command), []
    for served, worker_ms, door_ms, timings in rows:
        spent = json.loads(timings or "{}")
        least = max(door_ms, spent.get("frame", 0) + spent.get("engine", 0) + kept) if served else door_ms
        reads.append((bool(served), worker_ms, door_ms, least))
    return reads


def _shares(values: list[float]) -> dict[str, float]:
    return {share: round(sorted(values)[min(len(values) - 1, int(len(values) * at))], 1)
            for share, at in (("p50", 0.5), ("p95", 0.95))}


def forbidding(verdict: str, classes: Iterable[str]) -> list[str]:
    """Those of a read's classes that forbid a switch. The name of an excuse beside another difference is none, and
    neither is a part that was not compared."""
    if verdict not in ("differs", ONLY_THE_DOOR):
        return []
    return [cls for cls in classes if cls not in _EXCUSES and not cls.startswith(_NOT_COMPARED)
            and reply_judge.blocks(cls)]


def _share(count: int, population: int) -> dict[str, Any]:
    """Rounding at four places can make a failing share look like a pass."""
    return {"count": count, "share": count / population if population else None}


def _part(count: int, whole: int) -> dict[str, Any]:
    return {"count": count, "share": round(count / whole, 4) if whole else None}
