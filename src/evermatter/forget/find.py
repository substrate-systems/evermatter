"""`forget.find`: every stored place that still holds a statement's words. It reads and changes nothing."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .. import access, request_budget
from ..cli_ops import OpError
from . import reply
from .folders import Places
from .letters import Wordings
from .reply import Outdated, Part, Position
from .scan import Clock, Run, Scan
from .unpack import Stopped

MAX_WORDINGS = 10
#: Kept from the request's own time for reading the listed texts again and for the reply.
_REPLY_RESERVE_SECONDS = request_budget.DELIVERY_RESERVE_SECONDS + 5.0
_WAIT_SECONDS = 600.0
_RUNS_KEPT = 4
_FINISHED_KEPT_SECONDS = 1800.0
_ROOM_FOR_NUMBERS = 500
_MARK_RE = re.compile(
    r"(?P<run>[0-9a-f]{16}):(?P<full>p?)(?P<place>\d{1,9}):(?P<item>\d{1,9}):(?P<offset>\d{1,9}):(?P<check>[0-9a-f]{16})", re.ASCII)


def owner_only() -> OpError:
    """The one refusal of every caller but the owner with full access. It never depends on what is stored."""
    return OpError(
        "FORGET_OWNER_ONLY",
        "Only the owner of this memory, with full access, can search for something to forget.",
        "Ask the owner to do this from their own connection.",
    )


def find(
    vault_root: Path, wordings: Sequence[str], known: Sequence[str] | None = None,
    next: str | None = None,  # noqa: A002 - the public argument name
) -> dict[str, Any]:
    from ..governance import egress
    from ..governance.principal import effective_principal

    if not egress.unrestricted_content_access(vault_root, effective_principal()):
        raise owner_only()
    _require_wordings(wordings)
    try:
        return _find(Path(vault_root), wordings, tuple(known or ()), next)
    except (OpError, request_budget.ReadBudgetExhausted):
        raise
    except Exception:  # noqa: BLE001 - an unforeseen error can carry stored text or a wording in its message
        # Without its cause: a log of this error must not hold what the search was for.
        raise OpError(
            "FORGET_FIND_FAILED",
            "The search failed before it was complete. Nothing was changed.",
            "Call it again with the same arguments. If it fails again, run it on the computer that keeps the memory.",
        ) from None


def _require_wordings(wordings: Sequence[str]) -> None:
    if not wordings:
        raise OpError(
            "FORGET_WORDINGS_MISSING", "No wording was given.",
            "Give between one and ten wordings: the words to look for, in every form you can think of.",
        )
    if len(wordings) > MAX_WORDINGS:
        raise OpError(
            "FORGET_WORDINGS_TOO_MANY", f"{len(wordings)} wordings were given and at most {MAX_WORDINGS} are searched.",
            f"Keep the {MAX_WORDINGS} most telling wordings and search for the others in a second call.",
        )
    empty = [str(number) for number, wording in enumerate(wordings, 1) if not wording.strip()]
    if empty:
        raise OpError(
            "FORGET_WORDING_EMPTY", f"Wording {', '.join(empty)} is empty.",
            "Write the words to look for there, or leave that wording out.",
        )


def _start_again(message: str) -> OpError:
    return OpError(
        "FORGET_NEXT_OUTDATED", message,
        "Call the search again with the same wordings and without `next`, then go on from the new list.",
    )


#: The searches that a later call can go on with. They are lost with the process.
_runs: dict[str, Run] = {}
_runs_lock = threading.Lock()
_sweeper: threading.Timer | None = None


def _sweep() -> None:
    """Drop each finished search that nobody asked for in half an hour, and look again while one is kept."""
    global _sweeper
    with _runs_lock:
        old = time.monotonic() - _FINISHED_KEPT_SECONDS
        for name in [name for name, run in _runs.items() if run.ties.done and run.asked_at <= old]:
            del _runs[name]
        _sweeper = None
        if _runs:
            _sweeper = threading.Timer(_FINISHED_KEPT_SECONDS / 6, _sweep)
            _sweeper.daemon = True
            _sweeper.start()


def _run(asked: str, name: str, key: bytes = b"") -> Run | None:
    with _runs_lock:
        if not name:
            run = Run(asked, asked_at=time.monotonic())
            run.key = key or run.secret
            while len(_runs) >= _RUNS_KEPT:
                # A finished search can be made again, and one that still runs would lose what it has read.
                del _runs[min(_runs, key=lambda name: (not _runs[name].ties.done, _runs[name].asked_at))]
            _runs[run.name] = run
            return run
        run = _runs.get(name)
        if run is not None and run.asked == asked:
            run.asked_at = time.monotonic()
            return run
    return None


def _left() -> float | None:
    """The seconds that this call still has; None where nobody waits with a time limit."""
    request_budget.checkpoint()
    budget = request_budget.current()
    return None if budget is None else budget.remaining()


def _find(vault_root: Path, wordings: Sequence[str], known: tuple[str, ...], next_: str | None) -> dict[str, Any]:
    mark = _MARK_RE.fullmatch(next_ or "")
    if next_ is not None and mark is None:
        raise _start_again("`next` is not a value that this search gave.")
    clock = Clock(_left, _REPLY_RESERVE_SECONDS, request_budget.DELIVERY_RESERVE_SECONDS)
    asked = hashlib.sha256(repr((str(vault_root), tuple(wordings), known)).encode("utf-8", "surrogatepass")).hexdigest()
    # The number in `next` stands on names that a reply may not say. Only where any process can go on with it, and the
    # caller thus reads the files himself, is it made with a key that each process finds.
    key = b"" if clock.limited else repr(access.policy_file_stamp(vault_root)).encode()
    run = _run(asked, mark["run"] if mark else "", key)
    if run is None:
        if clock.limited:
            raise _start_again("This search is no longer known here, as after a restart of the program.")
        # With no time limit the whole search runs again, and the check numbers tell whether its lists are the same.
        run = _run(asked, "", key)
    assert run is not None
    left = _left()
    if not run.lock.acquire(timeout=_WAIT_SECONDS if left is None else max(0.0, left - _REPLY_RESERVE_SECONDS)):
        raise OpError("FORGET_FIND_RUNNING", "An earlier call of this search is still running.", "Make the same call again.")
    try:
        return _answer(run, vault_root, wordings, known, mark, clock)
    except Outdated:
        raise _start_again("A text of the list has changed since its last part.") from None
    finally:
        run.lock.release()
        if _sweeper is None:
            _sweep()


def _answer(
    run: Run, vault_root: Path, wordings: Sequence[str], known: tuple[str, ...], mark: re.Match[str] | None, clock: Clock,
) -> dict[str, Any]:
    def look() -> None:
        if clock():
            raise Stopped

    started = time.monotonic()
    words, places = Wordings(wordings, look), Places(vault_root)
    scan = Scan(run, words, places, clock)
    complete = scan.go(known)
    # What was kept for the reply may be used now.
    clock.moved = False
    at = Position(int(mark["place"]), int(mark["item"]), int(mark["offset"])) if mark else Position()
    if at.place > len(run.places) or at.item > len(run.ties.items) or (
        mark is not None and not at.offset and not mark["full"] and mark["check"] != _check(run, at)
    ):
        raise _start_again("The lists have changed since their last part.")
    unread = Counter(run.unread.values()) + Counter(run.elsewhere.values())
    left, counted = (Counter(), True) if complete else places.left(run.rank, run.done, run.derived, clock.last)
    answer: dict[str, Any] = {
        "summary": reply.summary(
            len(run.places), len(run.ties.items), sum((unread + left).values()),
            elsewhere=not places.helpers_here, complete=complete,
        ),
        # With room for the longest steps; the right ones follow when the places are listed.
        "next_steps": reply.steps(more=True, closed=len(run.places) if scan.homes.closed else 0),
        "strongest_answer": reply.STRONGEST_ANSWER,
        "notes": _notes(words, known, run, complete=complete, counted=counted),
        "found": [], "found_not_shown": len(run.places),
        "to_read": {"texts": []},
        "not_checked": reply.not_checked(unread + left, elsewhere=not places.helpers_here, states=places.other_states),
        "nothing_removed": True,
        "diagnostics": {
            "files_read": run.files, "files_not_reached": sum(left.values()), "stopped_early": not complete,
            "seconds": round(time.monotonic() - started, 1), "places": [], "not_checked_paths": [],
        },
    }
    part = Part(scan, reply.LIMIT_BYTES - reply.size(answer) - _ROOM_FOR_NUMBERS)
    listed = answer["to_read"]
    if mark is not None and mark["full"]:
        return _in_full(part, run, at, mark["check"], answer)
    try:
        if scan.homes.closed and (run.places or run.ties.items):
            # Where the pages stand now is learned before the first text, and the next call goes on with it.
            scan.homes.learn()
        after = part.fill(at, check=mark["check"] if mark else "", complete=complete)
    except Stopped:
        after = at
    run.handed = max(run.handed, after.place + (after.offset > 0))
    answer["found"], listed["texts"], answer["found_not_shown"] = part.found, part.to_read, len(run.places) - after.place
    answer["diagnostics"]["places"] = part.references
    if complete:
        listed["not_read"] = len(run.ties.items) - after.item + sum(number < after.item for number in run.withheld)
        if run.withheld:
            answer["notes"].append(reply.KEPT_BACK)
    if more := not complete or answer["found_not_shown"] > 0 or after.item < len(run.ties.items):
        listed["next"] = f"{run.name}:{after.place}:{after.item}:{after.offset}:{part.going_on[:16] or _check(run, after)}"
    answer["next_steps"] = reply.steps(more=more or any("full" in entry for entry in part.found), closed=len(run.closed))
    try:
        answer["diagnostics"]["not_checked_paths"] = part.paths(list(run.unread))
    except Stopped:
        pass
    return answer


def _in_full(part: Part, run: Run, at: Position, check: str, answer: dict[str, Any]) -> dict[str, Any]:
    """One listed place whole, in as many parts as its text takes."""
    if at.place >= len(run.places):
        raise _start_again("The lists have changed since their last part.")
    left = part.whole(at.place, at.offset, check)
    answer["next_steps"] = reply.steps(more=True, closed=len(run.closed))
    answer["found"], answer["found_not_shown"] = part.found, 0
    answer["summary"] = f"Here is found place {at.place + 1} in full{', with more to come' if left is not None else ''}. Nothing was removed."
    if left is not None:
        answer["to_read"]["next"] = f"{run.name}:p{at.place}:0:{left}:{check}"
    return answer


def _check(run: Run, at: Position) -> str:
    """A number for what the lists gave before a position. It holds no word of them."""
    before = [place.at for place in run.places[: at.place]], [item.text.at for item in run.ties.items[: at.item]]
    return hashlib.blake2b(repr(before).encode("utf-8", "replace"), key=run.key[:64], digest_size=8).hexdigest()


def _notes(words: Wordings, known: tuple[str, ...], run: Run, *, complete: bool, counted: bool) -> list[str]:
    notes = [reply.NO_LINK, *([reply.DELETED_ROWS] if run.databases else [])]
    if words.short:
        notes.append(
            f"Wording {reply.numbers(words.short)} is very short, so it finds many places. Many of them can be other words that contain it, "
            "and files that are no text were not searched for it."
        )
    if not counted:
        notes.append("There was no time to count every file that is not read yet. The number is higher than the one given.")
    if not complete:
        notes.append(
            "The search stopped early. The files that it did not reach are counted under not_checked, and linked texts can "
            "still be missing. Call again with `next` from to_read: the search goes on from the last place read."
        )
        return notes
    notes += [reply.LAST_LOOK, reply.UNKNOWN_FORMS, reply.WHOLE_WORDS]
    if missing := [number for number in range(1, len(known) + 1) if number not in run.ties.met]:
        notes.append(f"Known page {reply.numbers(missing)} was not found. Check its reference or path.")
    return notes
