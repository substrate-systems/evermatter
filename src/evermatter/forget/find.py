"""`forget.find`: every stored place that still holds a statement's words. It reads and changes nothing."""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .. import request_budget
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


#: The searches that a later call can go on with, the last used one last. They are lost with the process.
_runs: OrderedDict[str, Run] = OrderedDict()
_runs_lock = threading.Lock()


def _run(asked: str, name: str) -> Run | None:
    with _runs_lock:
        if not name:
            run = Run(asked)
            _runs[run.name] = run
            while len(_runs) > _RUNS_KEPT:
                _runs.popitem(last=False)
            return run
        run = _runs.get(name)
        if run is not None and run.asked == asked:
            _runs.move_to_end(name)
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
    run = _run(asked, mark["run"] if mark else "")
    if run is None:
        if clock.limited:
            raise _start_again("This search is no longer known here, as after a restart of the program.")
        # With no time limit the whole search runs again, and the check numbers tell whether its lists are the same.
        run = _run(asked, "")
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


def _answer(
    run: Run, vault_root: Path, wordings: Sequence[str], known: tuple[str, ...], mark: re.Match[str] | None, clock: Clock,
) -> dict[str, Any]:
    def look() -> None:
        if clock():
            raise Stopped

    started = time.monotonic()
    words, places = Wordings(wordings, look), Places(vault_root)
    scan = Scan(run, words, places, clock)
    # A text that was too slow to show beside the reading gets a call of its own.
    complete = run.ties.done if run.slow is not None else scan.go(known)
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
        "next_steps": reply.steps(more=True),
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
    after = part.fill(at, check=mark["check"] if mark else "", complete=complete)
    answer["found"], listed["texts"], answer["found_not_shown"] = part.found, part.to_read, len(run.places) - after.place
    answer["diagnostics"]["places"] = part.references
    if complete:
        listed["not_read"] = len(run.ties.items) - after.item
    if not complete or answer["found_not_shown"] or listed["not_read"]:
        listed["next"] = f"{run.name}:{after.place}:{after.item}:{after.offset}:{part.going_on[:16] or _check(run, after)}"
    elif not any("full" in entry for entry in part.found):
        answer["next_steps"] = reply.steps(more=False)
    answer["diagnostics"]["not_checked_paths"] = part.paths(list(run.unread))
    return answer


def _in_full(part: Part, run: Run, at: Position, check: str, answer: dict[str, Any]) -> dict[str, Any]:
    """One listed place whole, in as many parts as its text takes."""
    if at.place >= len(run.places):
        raise _start_again("The lists have changed since their last part.")
    left = part.whole(at.place, at.offset, check)
    answer["found"], answer["found_not_shown"] = part.found, 0
    answer["summary"] = f"Here is found place {at.place + 1} in full{', with more to come' if left is not None else ''}. Nothing was removed."
    if left is not None:
        answer["to_read"]["next"] = f"{run.name}:p{at.place}:0:{left}:{check}"
    return answer


def _check(run: Run, at: Position) -> str:
    """A number for what the lists gave before a position. It holds no word of them."""
    before = [place.at for place in run.places[: at.place]], [item.text.at for item in run.ties.items[: at.item]]
    return hashlib.sha256(repr(before).encode("utf-8", "replace")).hexdigest()[:16]


def _notes(words: Wordings, known: tuple[str, ...], run: Run, *, complete: bool, counted: bool) -> list[str]:
    notes = [reply.NO_LINK]
    if words.short:
        numbers = ", ".join(map(str, words.short))
        notes.append(
            f"Wording {numbers} is very short, so it finds many places. Many of them can be other words that contain it, "
            "and files that are no text were not searched for it."
        )
    if not counted:
        notes.append("There was no time to count every file that is not read yet. The number is higher than the one given.")
    if not complete:
        notes.append(
            "The search stopped early. The files that it did not reach are counted under not_checked, and linked texts can "
            "still be missing. Call again with `next` from to_read: the search goes on from the last place read."
        )
    elif missing := [str(number) for number in range(1, len(known) + 1) if number not in run.ties.met]:
        notes.append(f"Known page {', '.join(missing)} was not found. Check its reference or path.")
    return notes
