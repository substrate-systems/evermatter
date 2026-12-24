"""The read door's shadow: what the engine would have answered, beside what the worker did answer (design D10).

For a command in ``shadow`` the worker answers every request, as if no door existed. The door gets a copy of the
request, and the worker's reply once that is whole. It runs the whole served flow on the copy, except that it writes no
receipt and nothing leaves, and it compares the two replies here with the judge of the conformance scoreboard.

One row per read of the owner's says what became of it, in a private store beside the vault's other state. For two
replies that differ the row names the classes, which are JSON paths, and holds the request, so that the read can be
repeated. No row holds a value from a reply, nor a name that its owner gave a field. Every other request leaves no row,
only a count (``Tally``), so no other caller can push a row out. ``Shadow.summary`` adds both up for the service status,
and names every reason that still forbids a switch.

For a command that is ``on``, the door keeps some of the replies that it served, and the worker answers the same request
after the caller has the reply (``DoorUpstream.compare_served``). These pairs are judged, kept and counted here as well.
Once a second read confirms that such a reply was wrong, the store also keeps that the worker answers the command for the
rest of this release (``Shadow.withdrawn``), so that a door that starts again still knows it.

A change of the store between the two reads explains a difference as well as a fault does, and so does a save that failed
between them, which each process tells the caller of. Both then read once more, and the result of that takes the first
one's place (``settled``). A governance difference counts at once: no change excuses it.
"""

from __future__ import annotations

import contextlib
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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import __version__, read_door, reply_judge, sidecar_store, state_paths
from .write_intake_notice import NOTICE_KEY, agree

log = logging.getLogger(__name__)

SIDECAR_NAME = ".read-door-shadow.sqlite"
#: How many rows the store keeps, the newest ones, so that it cannot grow without end. An older read stays in every count,
#: by its reason, its verdict and its classes; only its request goes, so nobody can repeat it from here.
KEPT_ROWS = 20_000
#: The same for a read that forbids a switch, which has room of its own: equal reads never push that evidence out.
KEPT_BLOCKING = 5000
#: How many of the last answered reads the times in the status come from.
_TIMED_ROWS = 1000
#: The budgets for which the status says what a caller would wait (``read_door.budget_ms``).
_BUDGETS_MS = (250, 500, 1000, 2000, 4000)

#: What a switch needs: this many comparisons, of this many different requests, and so many equal replies among a
#: thousand of them.
ENOUGH_READS = 1000
ENOUGH_REQUESTS = 100
EQUAL_IN_A_THOUSAND = 999
#: Of the reads that the engine answered, how many in a hundred may go without a comparison: past it, the equal ones may
#: be the easy ones.
NOT_COMPARED_IN_A_HUNDRED = 10
#: How far a file's time may lie behind the clock: the kernel stamps a file with its last tick.
_FILE_TICK_SECONDS = 0.01

#: The second in which a rendered collection was written, wherever a reply states it: each process writes its own.
_CLOCK = re.compile(rb'(generated_at[\\": ]+)[0-9T:.-]+Z')  # nosemgrep: ep-word-regex -- one field's own form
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
#: Why two replies were not compared although both are there: the store changed between the reads, the two processes told
#: of failed saves differently, one had no time to count or to name them, or the worker no longer knew what its read
#: leaves to record.
STORE_MOVED, NOTICE_DIFFERED, NOTICE_UNKNOWN, MARKS_UNKNOWN = (
    "store_moved", "notice_differed", "notice_unknown", "marks_unknown")
#: Why a search was not compared: the worker's own was cut (``read_door.CUT_SEARCH``).
WORKER_CUT = "worker_cut"
#: The verdict on two recalls of which the connector cut one to its caller's size, when only one of them had to tell its
#: caller something once. That part takes room, so what the cut left out says nothing of the engine. The copy that asks
#: again is told nothing, and neither is the worker.
TOLD_APART = "told_apart"
#: Those of them after which both read once more.
_ASKED_AGAIN = (STORE_MOVED, NOTICE_DIFFERED, NOTICE_UNKNOWN, TOLD_APART)
#: The verdict on a read whose worker could not count yet what cites the page: a start of the worker, no fault of the
#: engine, and no comparison either.
WORKER_WARMING = "worker_warming"
#: What such a worker says in place of the list. No other key stands beside the state.
_NOT_COUNTED = ({"state": "unavailable"}, {"state": "warming"})
#: Stands in the place of a reason in the row of a reply that the door served. No share of the answered reads counts it.
SAMPLED = read_door.SERVED.decode("ascii")
#: The class of two replies that tell of failed saves differently, also when both are asked twice.
NOTICE = "notice"
#: The parts of a recall that its caller is told once. The worker told them itself, so this door's copy cannot say the
#: same, and neither side's is compared. What stands behind the prefix counts apart, never as equal.
TOLD_ONCE = ("episode_due", "upkeep", "vocabulary_delta")  # nosemgrep: ep-word-set -- the packet's own closed member names
_NOT_COMPARED = "not_compared:"

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS reads (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, release TEXT NOT NULL, command TEXT NOT NULL,
  copy TEXT,                -- the id of the copy that the door got
  canary INTEGER NOT NULL,  -- whether the service's own canary asked
  reason TEXT,              -- why the engine did not answer, NULL when it did, or 'served' when its reply had left
  verdict TEXT,             -- for an answer: same, differs, or why it was not compared; else what only the door kept back
  moved INTEGER NOT NULL,   -- whether the store changed between the two reads
  blocks INTEGER NOT NULL,  -- whether it forbids a switch
  classes TEXT, request TEXT, input TEXT, worker_ms REAL, door_ms REAL, timings TEXT)""",
    "CREATE INDEX IF NOT EXISTS reads_by_blocks ON reads (blocks)",
    # The reads without a row. Under the class '' stand the reads, under every other class those that had it.
    """CREATE TABLE IF NOT EXISTS tallies (
  release TEXT NOT NULL, command TEXT NOT NULL, canary INTEGER NOT NULL, reason TEXT NOT NULL, verdict TEXT NOT NULL,
  class TEXT NOT NULL, since REAL NOT NULL, count INTEGER NOT NULL,
  PRIMARY KEY (release, command, canary, reason, verdict, class))""",
    # The commands that the door of a release gave back to the worker for good. Only the owner takes a row out.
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

    @classmethod
    def read(cls, body: bytes) -> Answer:
        """The answer in one MCP reply, JSON or an event stream. Raises ``ValueError`` when it holds none."""
        message = _message(_CLOCK.sub(rb"\1", body).decode("utf-8"))
        result = message.get("result")
        if not isinstance(result, dict) or result.get("isError") is True:
            code = _CODE.match(_said(message))
            return cls(None, None, code[1] if code else "UNNAMED")
        structured = result.get("structuredContent")
        if (result.get("_meta") or {}).get("fastmcp", {}).get("wrap_result"):
            structured = structured["result"]
        if isinstance(structured, dict) and isinstance(error := structured.get("error"), dict):
            # The tool words its refusal in a reply of its own (`command_surface.agent_refusal_result`).
            return cls(None, None, str(error.get("code") or "UNNAMED"))
        content = [
            {**part, "text": _same_or_text(part["text"], structured)} if isinstance(part, dict) and "text" in part
            else part for part in result.get("content") or ()]
        return cls(structured, {**message, "result": {**result, "structuredContent": None, "content": content}}, None)


def _said(message: dict[str, Any]) -> str:
    """The text of a refusal: the tool's own, or the protocol's."""
    try:
        return str(message["error"]["message"] if "error" in message else message["result"]["content"][0]["text"])
    except (KeyError, IndexError, TypeError):
        return ""


def _message(text: str) -> dict[str, Any]:
    if not text.lstrip().startswith("{"):
        # The last event that answers the call. A line ends at a newline only: JSON may hold other separators.
        events = ("\n".join(line[5:].strip() for line in event.split("\n") if line.startswith("data:"))
                  for event in text.replace("\r\n", "\n").split("\n\n"))
        text = next((data for data in reversed(list(events)) if '"jsonrpc"' in data), "")
    message = json.loads(text)
    if not isinstance(message, dict) or not {"result", "error"} & message.keys():
        raise ValueError("the reply answers no call")
    return message


def _same_or_text(text: str, structured: Any) -> Any:
    """The text of a reply that repeats its structured result, as a mark that it does; any other text as it is."""
    try:
        return {"repeats": True} if json.loads(text) == structured else text
    except ValueError:
        return text


def _warm(mine: dict[str, Any], its: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """The reply ``mine`` of a worker without a resolver as one with a resolver may give it, and the classes of the
    differences from ``its`` that this takes away. Whatever else differs still does."""
    from . import picture_pointers

    warm = {name: _titled(value, its.get(name)) if name == "body" else value for name, value in mine.items()
            if name != "pictures_unchecked" or name in its or value != picture_pointers.NOT_READY}
    return warm, [f"$.reply.{name}:{'value' if name in warm else 'missing'}"
                  for name in mine if name not in warm or warm[name] != mine[name]]


def _titled(stored: Any, shown: Any) -> Any:
    """``shown`` when it is the text ``stored`` with nothing but titles in place of the targets of its links; else
    ``stored``. That a title is the right one is not decided here."""
    from . import vault

    if not isinstance(stored, str) or not isinstance(shown, str) or stored == shown:
        return stored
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
        done, at = link.end(), end + 2
    return shown if shown[at:] == stored[done:] else stored


def _uncounted(mine: Any, its: Any) -> bool:
    """Whether only the engine could say what cites the page. An engine without a list of its own is not excused."""
    if not isinstance(mine, dict) or not isinstance(its, dict) or mine.get("cited_by") not in _NOT_COUNTED:
        return False
    return isinstance(block := its.get("cited_by"), dict) and block.get("state") == "ready"


def _once(mine: dict[str, Any], its: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Two recalls without the parts that a caller is told once, and the classes that name those of either side. A full
    reply keeps some under ``diagnostics``, and counts the characters of each: a part of one side only takes the counts
    with it."""
    def split(reply: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        inner = reply.get("diagnostics")
        parts = {name: value for held in (reply, inner) if isinstance(held, dict)
                 for name, value in held.items() if name in TOLD_ONCE}
        rest = {name: value for name, value in reply.items() if name not in TOLD_ONCE}
        if isinstance(inner, dict):
            rest["diagnostics"] = {name: value for name, value in inner.items() if name not in TOLD_ONCE}
        return rest, parts

    (mine, told), (its, tells) = split(mine), split(its)
    if told != tells:
        for reply in (mine, its):
            if isinstance((held := reply.get("diagnostics") or {}).get("budget"), dict):
                held["budget"] = {name: value for name, value in held["budget"].items()
                                  if name not in read_door.SIZES}
    return mine, its, [f"{_NOT_COMPARED}{name}" for name in TOLD_ONCE if name in told or name in tells]


@dataclass(frozen=True)
class Compared:
    verdict: str
    classes: tuple[str, ...] = ()
    #: How the two notices of failed saves differ, if they do: ``NOTICE_DIFFERED`` or ``NOTICE_UNKNOWN``.
    notice: str | None = None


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


def handed_back(worker: bytes, left: list[str] | None, kept_back: dict[str, str]) -> Compared | None:
    """The verdict on a read that the door handed back because its release kept something back: None when the worker
    kept the same back."""
    alone = _alone(kept_back, left)
    return _unavailable(Answer.read(worker)) or Compared(ONLY_THE_DOOR, tuple(dict.fromkeys(alone))) if alone else None


def compare(worker: bytes, door: bytes, marks: tuple[list[str], list[str]] | None = None,
            kept_back: dict[str, str] | None = None, *, recall: bool = False) -> Compared:
    """The judge's verdict on two MCP replies to one request, a ``recall`` or a read.

    ``marks`` is what the two reads leave to record, or None when the worker cannot say. ``kept_back`` is what the
    door's filter took out of the engine's reply. It counts although it never left (``_alone``). What a notice, unknown
    marks or a change of the store make of it, ``settled`` says.
    """
    ours, theirs = Answer.read(worker), Answer.read(door)
    if unavailable := _unavailable(ours):
        return unavailable
    mine, its = ours.result, theirs.result
    # Each process looks up the failed saves for itself, at its own moment and within its own time.
    notice = None
    if isinstance(mine, dict) and isinstance(its, dict) and mine.get(NOTICE_KEY) != its.get(NOTICE_KEY):
        notice = NOTICE_UNKNOWN if agree(mine.get(NOTICE_KEY), its.get(NOTICE_KEY)) is None else NOTICE_DIFFERED
        mine, its = ({name: value for name, value in reply.items() if name != NOTICE_KEY} for reply in (mine, its))
    apart: list[str] = []
    if recall and isinstance(mine, dict) and isinstance(its, dict):
        mine, its, apart = _once(mine, its)
    # Each process writes its rows in its own order.
    left, kept = (sorted(mark for mark in found if not mark.startswith((f"{read_door.WITHHELD}:", f"{read_door.FILTERED}:")))
                  for found in marks or ([], []))
    if read_door.mark({"kind": read_door.CUT_SEARCH}) in left:
        alone = _alone(kept_back or {}, marks[0])
        return Compared("differs" if alone else WORKER_CUT, tuple(alone))
    cold = read_door.mark({"kind": read_door.COLD_TITLES})
    excused = []
    if cold in left:
        left = [mark for mark in left if mark != cold]
        if isinstance(mine, dict) and isinstance(its, dict):
            mine, excused = _warm(mine, its)
    if uncounted := _uncounted(mine, its):
        mine, its = ({name: value for name, value in reply.items() if name != "cited_by"} for reply in (mine, its))
    diffs = reply_judge.classify(
        {"reply": mine, "intents": {"marks": left}}, {"reply": its, "intents": {"marks": kept}}, reply_judge.name)
    if ours.refused != theirs.refused:
        diffs.append(reply_judge.Diff(f"$.refused.{ours.refused}:{'missing' if theirs.refused is None else 'value'}", ""))
    if not diffs and notice is None and ours.around != theirs.around:
        diffs = reply_judge.classify(
            {"reply": ours.around, "intents": {}}, {"reply": theirs.around, "intents": {}}, reply_judge.name)
    classes = [diff.cls for diff in diffs]
    alone = _alone(kept_back or {}, None if marks is None else marks[0])
    if recall and classes and not alone and ours.refused == theirs.refused:
        if marks is not None and cold in marks[0]:
            return Compared(WORKER_WARMING, tuple(dict.fromkeys(classes)), notice)
        if _cut_apart(ours.result, theirs.result, told=bool(apart) or notice is not None):
            return Compared(TOLD_APART, tuple(dict.fromkeys([*classes, *apart])), notice)
    classes += alone
    if uncounted and not classes:
        return Compared(WORKER_WARMING, ("$.reply.cited_by", *excused), notice)
    if uncounted:
        classes.append(WORKER_WARMING)
    if excused and not classes:
        return Compared(read_door.COLD_TITLES, tuple(excused), notice)
    if excused:
        classes.append(read_door.COLD_TITLES)
    return Compared("differs" if classes else "same", tuple(dict.fromkeys([*classes, *apart])), notice)


def _cut_apart(mine: Any, its: Any, *, told: bool) -> bool:
    """Whether the connector cut either recall to its size, and what a caller is ``told`` once differs between the two
    or was cut itself."""
    from .recall_fit import OMITTED

    cuts = [reply.get(OMITTED) or () for reply in (mine, its) if isinstance(reply, dict)]
    return any(cuts) and (told or any(name in cut for cut in cuts for name in TOLD_ONCE))


def settled(compared: Compared, *, moved: bool, marked: bool, again: bool) -> Compared:
    """What one read counts as: whether the store ``moved`` between the two reads, whether what both leave to record was
    compared (``marked``), and whether this is the read asked ``again``.

    A difference that something else explains is no comparison, unless the caller may not see what the engine sent. Two
    notices of failed saves that differ are a difference once both were asked twice. Beside another difference nobody is
    asked again: that one counts by itself. A process that had no time to count or to name the saves is no comparison,
    however often. Unknown marks explain no difference: they only keep equal replies from counting as equal.
    """
    if compared.verdict not in JUDGED or reply_judge.GOVERNANCE in compared.classes:
        return compared
    verdict, classes, notice = compared.verdict, compared.classes, compared.notice
    if moved and (notice or verdict == "differs"):
        return Compared(STORE_MOVED, classes)
    if notice and verdict != "differs" and (notice == NOTICE_UNKNOWN or not again):
        return Compared(notice, classes)
    if notice == NOTICE_DIFFERED and again:
        verdict, classes = "differs", (NOTICE, *classes)
    return Compared(MARKS_UNKNOWN if verdict == "same" and not marked else verdict, classes)


def worth_repeating(compared: Compared) -> bool:
    """Whether the row keeps its request, so that somebody can look into a difference."""
    return any(not cls.startswith(_NOT_COMPARED) for cls in compared.classes)


def asks_again(compared: Compared) -> bool:
    """Whether both read once more, so that what lay between the first two reads no longer explains anything."""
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
    """The arguments of one shadowed request."""
    try:
        call = json.loads(body)
        found = call["params"].get("arguments") if scope["path"] == "/mcp" else call
    except (ValueError, KeyError, AttributeError, TypeError):
        return {}
    return found if isinstance(found, dict) else {}


def moment(root: Path) -> tuple[Any, ...]:
    """What the store's files are now: equal before and after two reads when no commit came between them."""
    from . import deferred_index
    from .collection_store import connection

    found = []
    for path in (connection.store_path(root), deferred_index.store_path(root)):
        for file in (path, path.with_name(f"{path.name}-wal")):
            with contextlib.suppress(OSError):
                seen = os.stat(file)
                found.append((file.name, seen.st_mtime_ns, seen.st_size))
    return tuple(found)


def moved(before: tuple[Any, ...], after: tuple[Any, ...], worker: WorkerReply | None) -> bool:
    """Whether a commit may lie between the two reads. ``before`` and ``after`` are the store's moments around the
    door's own. The worker's may have begun a little earlier, so a commit since it was asked counts too."""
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


def named(command: str, arguments: dict[str, Any]) -> tuple[str | None, str]:
    """What a request asked for, unless this service keeps no such content, and a digest that tells equal requests."""
    from .privacy_log import content_private_logging_enabled

    text = json.dumps([command, arguments], sort_keys=True, ensure_ascii=False, default=str)
    return None if content_private_logging_enabled() else text, hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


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
        with self._connection:
            for statement in _SCHEMA:
                self._connection.execute(statement)

    def close(self) -> None:
        self._connection.close()

    def keep(self, reads: list[Read], tallies: list[Tally], instead_of: str | None = None) -> None:
        """Keep ``reads``, and count ``tallies``. ``instead_of`` is the copy whose row goes: ``reads`` repeats it."""
        now = time.time()
        rows = [(
            now, __version__, read.command, read.copy, read.canary, read.reason,
            None if read.compared is None else read.compared.verdict, read.moved,
            read.compared is not None and any(forbidding(read.compared.verdict, read.compared.classes)),
            json.dumps(read.compared.classes) if read.compared is not None and read.compared.classes else None,
            read.request, read.input, read.worker_ms, read.door_ms,
            None if read.timings is None else json.dumps(read.timings),
        ) for read in reads]
        with self._lock, self._connection:
            if instead_of is not None:
                self._connection.execute("DELETE FROM reads WHERE copy = ?", (instead_of,))
            self._connection.executemany(
                "INSERT INTO reads (at, release, command, copy, canary, reason, verdict, moved, blocks, classes,"
                " request, input, worker_ms, door_ms, timings) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
            self._connection.executemany(
                "INSERT INTO tallies VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (release, command, canary, reason, verdict, class)"
                " DO UPDATE SET count = count + excluded.count, since = MIN(since, excluded.since)",
                [*((__version__, tally.command, tally.canary, tally.reason, "", "", now, tally.count) for tally in tallies),
                 *self._too_old()])
            self._summary = self._handed_back = None

    def _too_old(self) -> list[tuple[Any, ...]]:
        """Delete the rows past the two limits, and give what is still counted of them."""
        counted = []
        for blocks, limit in ((False, KEPT_ROWS), (True, KEPT_BLOCKING)):
            old = self._connection.execute(
                "SELECT id, release, command, canary, reason, verdict, at, classes FROM reads WHERE blocks = ?"
                " ORDER BY id DESC LIMIT -1 OFFSET ?", (blocks, limit)).fetchall()
            for _, release, command, canary, reason, verdict, at, classes in old:
                counted += [(release, command, canary, reason or "", verdict or "", cls, at, 1)
                            for cls in ("", *json.loads(classes or "[]"))]
            self._connection.executemany("DELETE FROM reads WHERE id = ?", [row[:1] for row in old])
        return counted

    def withdrawn(self) -> dict[str, dict[str, Any]]:
        """The commands that a door of this release gave back to the worker: where a served reply was wrong, and since
        when. Whoever cannot read this knows of no command that the engine may answer."""
        with self._lock:
            return {command: {"classes": json.loads(classes), "since": since} for command, since, classes in
                    self._connection.execute(
                        "SELECT command, since, classes FROM withdrawn WHERE release = ? ORDER BY command", (__version__,))}

    def withdraw(self, command: str, since: str, classes: list[str]) -> None:
        self._decide("INSERT OR REPLACE INTO withdrawn (release, command, since, classes) VALUES (?, ?, ?, ?)",
                     (__version__, command, since, json.dumps(classes)))

    def serve_again(self, command: str) -> None:
        self._decide("DELETE FROM withdrawn WHERE release = ? AND command = ?", (__version__, command))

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
                    "SELECT command FROM reads UNION SELECT command FROM tallies ORDER BY command")]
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
        found = self.summary().get(command)
        if found is not None:
            return found["this_release"]["blocks_a_switch"]
        with self._lock:
            found = self._of("the owner", "command = ? AND NOT canary AND release = ?", command, __version__)
        return found["blocks_a_switch"]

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
                        " WHERE reason IS NOT NULL AND NOT canary AND release = :release"
                        " UNION ALL SELECT command, reason, count, 0, NULL FROM tallies"
                        " WHERE reason != '' AND class = '' AND NOT canary AND release = :release"
                        ") GROUP BY command, reason", {"release": __version__})
                    if reason not in (*read_door.OUTSIDE, SAMPLED))
            return self._handed_back

    def _of(self, reader: str, chosen: str, *values: str) -> dict[str, Any]:
        def rows(what: str, more: str = "", table: str = "reads") -> list[tuple[Any, ...]]:
            return self._connection.execute(f"SELECT {what} FROM {table} WHERE {chosen} {more}", values).fetchall()

        ended: Counter[str] = Counter()
        verdicts: Counter[str] = Counter()
        uncompared: Counter[str] = Counter()  # the reads that the engine answered and nobody could compare
        classes: dict[str, Counter[str]] = defaultdict(Counter)
        parts: Counter[str] = Counter()  # what a judged recall held that its caller is told once
        counted_rows = (
            (reason or "", verdict or "", cls, count)
            for reason, verdict, found, count in rows("reason, verdict, classes, COUNT(*)", "GROUP BY reason, verdict, classes")
            for cls in ("", *json.loads(found or "[]")))
        for reason, verdict, cls, count in (*counted_rows, *rows("reason, verdict, class, count", table="tallies")):
            if cls:
                if cls.startswith(_NOT_COMPARED):
                    parts[cls.removeprefix(_NOT_COMPARED)] += count * (verdict in JUDGED)
                else:
                    classes[verdict][cls] += count
                continue
            ended[reason] += count
            if verdict:
                verdicts[verdict] += count
                if reason in ("", SAMPLED) and verdict not in JUDGED:
                    uncompared[verdict] += count
        outside = {reason: ended.pop(reason) for reason in read_door.OUTSIDE if reason in ended}
        answered, sampled = ended.pop("", 0), ended.pop(SAMPLED, 0)
        reads = answered + sum(ended.values())
        # A worker without its titles yet is no sign for the engine and none against it, so no share counts it.
        cold, judged = verdicts[read_door.COLD_TITLES], verdicts["same"] + verdicts["differs"]
        ((first, inputs),) = rows("MIN(at), COUNT(DISTINCT CASE WHEN verdict IN ('same', 'differs') THEN input END)")
        ((counted,),) = rows("MIN(since)", table="tallies")
        since = min((at for at in (first, counted) if at is not None), default=None)
        found = {cls for verdict in ("differs", ONLY_THE_DOOR) for cls in forbidding(verdict, classes[verdict])}
        kinds = [cls for cls in (*reply_judge.BLOCKING, NOTICE) if cls in found]
        others = sorted(found.difference(kinds))
        why = ", ".join(f"{verdict} {count}" for verdict, count in uncompared.most_common())
        more = []
        if verdicts["same"] * 1000 < judged * EQUAL_IN_A_THOUSAND:
            more.append(f"equal replies: {verdicts['same']} of {judged}, and a switch needs {EQUAL_IN_A_THOUSAND / 10}%")
        if judged < ENOUGH_READS:
            more.append(f"not known yet: {judged} of the {ENOUGH_READS} comparisons that a switch needs")
        if inputs < ENOUGH_REQUESTS:
            more.append(f"not known yet: {inputs} of the {ENOUGH_REQUESTS} different requests that a switch needs")
        if uncompared.total() * 100 > (answered + sampled) * NOT_COMPARED_IN_A_HUNDRED:
            more.append(f"too_many_not_compared: {uncompared.total()} of the {answered + sampled} reads that the engine answered"
                        f" ({why})")
        said = [*(f"{kind} differences" for kind in kinds),
                *([f"classes of differences that nobody has explained: {len(others)}"] if others else []), *more]
        read = [f"the engine would have answered {answered} of {reads} reads by {reader}"] if reads or not sampled else []
        if sampled:
            read.append(f"the worker also answered {sampled} of the reads that the door had served")
        return {
            "summary": (
                f"{'; '.join(read)}; "
                f"{verdicts['same']} of {judged} compared replies are the same"
                + (f", and {cold} more but for link titles that the worker did not have yet" if cold else "")
                + f"; {uncompared.total()} were not compared" + (f" ({why})" if why else "")
                + (f"; what forbids a switch: {'; '.join(said)}" if said else "; nothing here forbids a switch")),
            "since": None if since is None else datetime.fromtimestamp(since, UTC).isoformat(timespec="seconds"),
            "reads": reads,
            "answered": _part(answered, reads),
            "handed_back": {str(reason): _part(count, reads) for reason, count in ended.most_common()},
            # Of those handed back: how often the engine sent what only this door kept back. Each forbids a switch.
            ONLY_THE_DOOR: verdicts[ONLY_THE_DOOR],
            "not_an_owners_read": outside,
            # The replies that the door served and that were read again for a comparison. ``reads`` leaves them out.
            "sampled": sampled,
            "compared": judged,
            "same": _part(verdicts["same"], judged),
            "differs": _part(verdicts["differs"], judged),
            read_door.COLD_TITLES: {"count": cold},
            "not_compared": {verdict: count for verdict, count in sorted(verdicts.items()) if verdict not in JUDGED},
            # In how many of the compared recalls nobody compared this part.
            "parts_not_compared": {part: count for part, count in parts.most_common() if count},
            "classes": {verdict: dict(seen.most_common()) for verdict, seen in sorted(classes.items()) if seen},
            # Every reason that forbids a switch: the blocking classes, each class that nobody has explained, too small a
            # share of equal replies, too few comparisons or different requests to say, and too many reads that could not
            # be compared.
            "blocks_a_switch": [*kinds, *others, *more],
            # From here on only the rows that are still kept: a dropped row can only lower the number of requests.
            "distinct_inputs": inputs,
            "ms": self._times(rows(
                "worker_ms, door_ms, timings",
                f"AND (reason IS NULL OR reason = '{SAMPLED}') ORDER BY id DESC LIMIT {_TIMED_ROWS}")),
            # A sample holds only replies that the door served, so its reads would show the waits too short.
            "if_on_ms": self._waits(rows(
                "reason IS NULL, worker_ms, door_ms",
                f"AND worker_ms IS NOT NULL AND door_ms IS NOT NULL AND reason IS NOT '{SAMPLED}'"
                f" ORDER BY id DESC LIMIT {_TIMED_ROWS}")),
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
    def _waits(rows: list[tuple[Any, ...]]) -> dict[str, dict[str, float]]:
        """What a caller waits now, and would wait for the last reads if the door were asked first, for each budget that it
        could get. A read that the door hands back, or for which the budget is too short, takes the wait for the door and
        then the worker's whole time."""
        if not rows:
            return {}
        return {"worker": _shares([worker_ms for _, worker_ms, _ in rows])} | {
            f"budget_{budget}": _shares([
                door_ms if served and door_ms <= budget else min(door_ms, budget + read_door.SILENCE_MS) + worker_ms
                for served, worker_ms, door_ms in rows]) for budget in _BUDGETS_MS}


def _shares(values: list[float]) -> dict[str, float]:
    return {share: round(sorted(values)[min(len(values) - 1, int(len(values) * at))], 1)
            for share, at in (("p50", 0.5), ("p95", 0.95))}


def forbidding(verdict: str, classes: Iterable[str]) -> list[str]:
    """Those of a read's classes that forbid a switch. The mark of cold titles beside another difference is none, and
    neither is a part that was not compared."""
    if verdict not in ("differs", ONLY_THE_DOOR):
        return []
    return [cls for cls in classes if cls != read_door.COLD_TITLES and not cls.startswith(_NOT_COMPARED)
            and reply_judge.blocks(cls)]


def _part(count: int, whole: int) -> dict[str, Any]:
    return {"count": count, "share": round(count / whole, 4) if whole else None}
