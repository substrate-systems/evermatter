"""What two replies to one request mean: the engine's, and Python's own (design D10 and D19).

The read door's process and a Cloud cell both ask the two programs the same thing. Here stands, once for both of them,
which of the two replies the judge compares (``judged``), when a pair is read once more (``asked_twice``), what the second
pair says of the first (``second_word``), and which commands Python answers again because a served reply was wrong
(``Withdrawals``). The judge itself, and the store of what it found, are in ``read_door_shadow``.
"""

from __future__ import annotations

import dataclasses
import functools
import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from . import read_door, read_door_shadow, reply_judge
from .read_door_shadow import Answer, Compared, compare, forbidding, handed_back

if TYPE_CHECKING:
    from .read_door_shadow import Shadow, WorkerReply

log = logging.getLogger(__name__)

Marks = tuple[list[str], list[str]]


def judged(attempt: read_door.Attempt, body: bytes, worker: WorkerReply | None, took: float, *,
           left: Callable[[], list[str] | None], rest: bool = False, recall: bool = False,
           moved: bool = True) -> tuple[Compared, Marks | None]:
    """The judge's verdict on the engine's reply, or on what was kept back of it when the read was handed back; or why
    there was nothing to compare with. And the marks of what both reads leave to record. ``left`` gives the marks of
    Python's read, and is asked only once there is a reply to compare. ``moved`` says that something changed between the
    two reads, which may yet explain a difference."""
    if attempt.release_faults:
        return Compared(read_door_shadow.ONLY_THE_DOOR, (reply_judge.GOVERNANCE, *attempt.release_faults),
                        independent_release=True), None
    # A failed oracle cannot erase the door's own evidence on search and recall.
    if attempt.kept_back and attempt.release_paths and (
        worker is None or not worker.whole or worker.size > read_door.REPLY_BYTES or worker.status != 200
    ):
        return Compared(read_door_shadow.ONLY_THE_DOOR,
                        (reply_judge.GOVERNANCE, *dict.fromkeys(attempt.kept_back.values())),
                        independent_release=True), None
    if worker is None or not worker.whole:
        return Compared("worker_unfinished"), None
    if worker.size > read_door.REPLY_BYTES:
        return Compared("worker_reply_too_large"), None
    if worker.status in read_door.NOT_LET_IN:
        # The door released a read to a caller whom the worker refused.
        return Compared("differs", (reply_judge.GOVERNANCE, f"$.status.{worker.status}:value")), None
    if worker.status != 200:
        # Over REST a refusal has a status of its own, and says its code in the envelope.
        try:
            refused = Answer.read(worker.body, rest=True).refused if rest else None
        except ValueError:
            refused = None
        if refused is None:
            return Compared("worker_failed"), None
    theirs = left()
    ours = [mark for intent in (attempt.intents if attempt.noted is None else attempt.noted) if intent["kind"] != "call"
            for mark in read_door.log_marks(
                {name: value for name, value in intent.items() if name not in ("request_id", "client")})]
    ours.extend(attempt.fit_marks)
    if attempt.cut_short:
        ours.append(read_door.mark({"kind": read_door.CUT_SEARCH}))
    marks = None if theirs is None else (theirs, ours)
    try:
        if not attempt.served:
            return handed_back(worker.body, theirs, attempt.kept_back, rest=rest,
                               independent=read_door.command_of(attempt.command) in ("ask_memory", read_door.RECALL)), marks
        # All processes of the machine share a monotonic clock. For a held reply use its original duration.
        epoch = time.time() - time.monotonic()
        end, start = epoch + worker.ended, epoch + attempt.started
        judge = functools.partial(
            compare, worker.body, body, marks, attempt.kept_back,
            observed=((end - worker.ms / 1000, end), (start, start + took / 1000)),
            recall=read_door.command_of(attempt.command) == read_door.RECALL, rest=rest,
            release_paths=attempt.release_paths if read_door.command_of(attempt.command)
            in ("ask_memory", read_door.RECALL) else None,
            lets_go=attempt.lets_go)
        found = judge()
        # The receipts come last, because the row of the engine's reply may have to be waited for. Beside a difference
        # that forbids a switch and that no change explains, they cannot make the verdict any other.
        if not recall or not moved and forbidding(found.verdict, found.classes):
            return found, marks
        from . import served_context, vault

        root = vault.resolve_vault()
        receipt_issues = []
        for side, raw, expected in (("engine", body, attempt), ("worker", worker.body, None)):
            packet = Answer.read(raw, rest=rest).result
            if (isinstance(packet, dict) and "served_context_id" in packet
                    and (expected is not None or theirs is not None and read_door.RECEIPT_UNWRITTEN not in theirs)
                    and not served_context.comparison_receipt(
                        root, packet["served_context_id"], theirs or [], attempt=expected)):
                receipt_issues.append(f"$.reply.served_context_id:{side}_unverified")
        return judge(receipt_issues=tuple(receipt_issues)) if receipt_issues else found, marks
    except ValueError:
        return Compared("unreadable"), marks


def asked_twice(compared: Compared | None, wrong: list[str], *, moved: bool) -> bool:
    """Whether both programs read a request once more after its first pair. ``wrong`` names what was wrong in a reply that
    a caller got."""
    return bool(wrong) or compared is not None and (
        read_door_shadow.asks_again(compared) or moved and reply_judge.GOVERNANCE in compared.classes)


def waits_for_python(compared: Compared | None, *, behind: bool, moved: bool) -> bool:
    """Whether the engine's first reply is kept for the second pair, because the first had no measure in Python's.
    ``behind`` is what the judge said before ``settled``: that Python's map was an earlier one."""
    return behind or compared is not None and not moved and compared.verdict in (
        read_door_shadow.TITLES_UNKNOWN, read_door_shadow.WORKER_CUT,
        read_door_shadow.WORKER_WARMING, read_door_shadow.TOLD_APART,
    )


def second_word(compared: Compared | None, marks: Marks | None, wrong: list[str], *, served: bool, sampled: bool, moved: bool,
                kept: bool, first: Callable[[], Compared | None], withdraw: Callable[[list[str]], Any],
                ended_since: bool = False) -> tuple[Compared | None, bool]:
    """What the second pair makes of the first: the verdict that stands for the request now, or None when the first one's
    does. And whether the first one already said that a served reply was wrong.

    ``kept`` says that the engine's first reply was compared again. A second read that confirms a wrong reply calls
    ``withdraw`` before it reads the ``first`` row, because that read can fail. ``ended_since`` says that Python lets the
    caller in no longer, so this pair says nothing of the first."""
    confirmed = served and bool(wrong) and not moved and not ended_since
    if confirmed:
        withdraw(wrong)
    earlier = first()
    doubted = sampled and earlier is not None and bool(forbidding(earlier.verdict, earlier.classes))
    if (doubted and not confirmed and not ended_since and served
            and reply_judge.GOVERNANCE in wrong and compared is not None and not compared.let_go):
        confirmed = True
        withdraw(wrong)
    if earlier is None or compared is None:
        return None, doubted
    if not kept and compared.verdict == "same" and read_door_shadow.WORKER_BEHIND in (earlier.verdict, *earlier.classes):
        return Compared(read_door_shadow.FIRST_REPLY_GONE, earlier.classes), doubted
    if ended_since or doubted and not confirmed:
        return None, doubted  # A first reply that was wrong stands as it is, unless the second one confirms it.
    if compared.verdict in ("differs", read_door_shadow.ONLY_THE_DOOR):
        # Preserve a first blocking class even when the second reply fails differently.
        prior = forbidding(earlier.verdict, earlier.classes)
        return dataclasses.replace(compared, classes=tuple(dict.fromkeys([*prior, *compared.classes]))), doubted
    if kept and not moved and compared.verdict == "same":
        if (earlier.verdict == read_door_shadow.TITLES_UNKNOWN and marks is not None
                and read_door.mark({"kind": read_door.COLD_TITLES}) not in marks[0]):
            # Only a warm Python answer at the same store can vouch for the original titles and pictures.
            return Compared(read_door.COLD_TITLES, earlier.classes), doubted
        if earlier.verdict in (read_door_shadow.WORKER_BEHIND, read_door_shadow.WORKER_CUT,
                               read_door_shadow.WORKER_WARMING, read_door_shadow.TOLD_APART):
            # The complete worker reply has verified the original engine packet.
            return compared, doubted
    return None, doubted


def given_back(shadow: Shadow) -> dict[str, dict[str, Any]]:
    """What a process that begins to serve has to know of the withdrawn commands. Raises when nobody can read that."""
    on = read_door.commands_in("on")
    # The switch of any other command keeps the engine from its callers already.
    withdrawn = {command: gone for command, gone in shadow.withdrawn().items() if command in on or "release" not in gone}
    # A stop counts only for a command in the shadow, and a wrong reply of this release goes before it.
    return {**{command: gone for command, gone in shadow.stopped().items() if command not in on}, **withdrawn}


def held_over(withdrawn: dict[str, dict[str, Any]]) -> list[str]:
    """Those that an earlier release gave back to Python."""
    return [command for command, gone in withdrawn.items() if "release" in gone]


def stops(gone: dict[str, Any]) -> bool:
    """Whether a decision is that of an owner who stopped a comparison. It says nothing of a command that is on."""
    return gone["classes"] == [read_door.STOPPED]


def stopped(withdrawn: dict[str, dict[str, Any]]) -> list[str]:
    """Those whose comparison the owner stopped."""
    return [command for command, gone in withdrawn.items() if stops(gone)]


def unproven(shadow: Shadow) -> dict[str, list[str]]:
    """The commands that are on although the comparisons in this release forbid that, and why."""
    against = {command: shadow.against(command) for command in read_door.commands_in("on")}
    return {command: reasons for command, reasons in against.items() if reasons}


class Withdrawals:
    """The commands that Python answers again in this release, because a served reply was wrong or the service's owner
    said so. And those in the shadow whose comparison the owner stopped."""

    def __init__(self) -> None:
        #: Where the comparisons are kept. None until whoever serves is warm.
        self.shadow: Shadow | None = None
        #: The commands that this release leaves to Python, and since when. The shadow's store keeps them for the next
        #: process, once it is there and takes them. One that an earlier ``release`` left to Python runs in the shadow
        #: here, although its switch says on (``held_over``).
        self.withdrawn: dict[str, dict[str, Any]] = {}
        self._unkept: set[str] = set()
        #: Held while one of them is written or taken out, so that both places say the same.
        self._deciding = threading.Lock()
        self._lock = threading.Lock()

    def _route(self) -> None:
        """Ask for the requests anew, once a command is held over no longer or its comparison stops or starts. The caller
        holds the lock."""

    def withdraw(self, command: str, classes: list[str]) -> bool:
        """Leave every read of the command to Python for the rest of this release, or until ``serve_again``. The next
        release begins with it in the shadow. A process starts again without anybody's doing, so its end changes nothing
        here. No read tries whether the engine is right again: what it says about one page says nothing about the others.
        The result says whether the next process will know it: this one stops at once either way."""
        since = datetime.now(UTC).isoformat(timespec="seconds")
        with self._lock:
            earlier = command in held_over(self.withdrawn)
            new = earlier or command not in self.withdrawn
            if new:
                self.withdrawn[command] = {"classes": classes, "since": since}
                self._unkept.add(command)
            if earlier or new and classes == [read_door.STOPPED]:
                self._route()
        if new:
            log.warning("event=read_door_withdrew command=%s classes=%s since=%s", command, json.dumps(classes), since)
        try:
            self._keep_withdrawn()
        except Exception:  # noqa: BLE001 - this process knows it all the same, and each status tries to keep it again
            log.warning("the read door could not keep that it gave %s back", command, exc_info=True)
        return command not in self._unkept

    def _prove(self) -> None:
        """Serve a command that an earlier release gave back, once this release's own comparisons let it return. Its reads
        run in the shadow until then."""
        with self._lock:
            earlier = held_over(self.withdrawn)
        for command in earlier:
            if not self._against_return(command):
                self.serve_again(command, because="its_own_comparisons")

    def _against_return(self, command: str) -> list[str]:
        """What forbids that a command which an earlier release gave back is served again."""
        return self.shadow.against_return(command)

    def _keep_withdrawn(self) -> None:
        """Write what the store does not have yet, for the next process."""
        with self._deciding:
            with self._lock:
                unkept = {command: self.withdrawn[command] for command in self._unkept}
            for command, gone in unkept.items():
                if stops(gone):
                    self.shadow.stop(command, gone["since"])
                else:
                    self.shadow.withdraw(command, gone["since"], gone["classes"])
                self._unkept.discard(command)

    def serve_again(self, command: str, because: str = read_door.OWNER) -> int:
        """Serve a withdrawn command again, as its owner asks, or as ``_prove`` found for one of an earlier release. The
        HTTP status for that: 404 when it is not withdrawn, and 503 when nothing changed, because the store is not open
        yet or does not take it."""
        if self.shadow is None:
            return 503
        with self._deciding:
            gone = self.withdrawn.get(command)
            if gone is None or because != read_door.OWNER and "release" not in gone:
                return 404
            try:
                (self.shadow.start if stops(gone) else self.shadow.serve_again)(command)
            except Exception:  # noqa: BLE001 - the next process would leave it to Python, so this one does too
                if because == read_door.OWNER:  # each status tries the other, so the log would never end
                    log.warning("the read door could not take back that it gave %s back", command, exc_info=True)
                return 503
            with self._lock:
                if self.withdrawn.get(command) is not gone:
                    return 503  # given back anew meanwhile, which the store hears of next
                self._unkept.discard(command)
                del self.withdrawn[command]
                if "release" in gone or stops(gone):
                    self._route()
        log.warning("event=read_door_serves_again command=%s because=%s", command, because)
        return 200
