"""`forget.find`: every stored place that still holds a statement's words. It reads and changes nothing."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import request_budget
from ..cli_ops import OpError
from . import databases, folders, reply
from .letters import Wordings
from .scan import Place, Scan, Unchecked
from .ties import Ties, address

MAX_WORDINGS = 10
#: Kept from the request's own time for the ties, the texts to read and the reply.
_REPLY_RESERVE_SECONDS = request_budget.DELIVERY_RESERVE_SECONDS + 5.0
_NEXT_CHARS = 16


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
    offset = _offset(next)
    try:
        return _find(Path(vault_root), wordings, known or (), next, offset)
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


def _offset(mark: str | None) -> int:
    if mark is None:
        return 0
    number, colon, check = mark.partition(":")
    if not (colon and number.isascii() and number.isdigit() and len(number) < 9 and len(check) == _NEXT_CHARS):
        raise _list_changed("`next` is not a value that this search gave.")
    return int(number)


def _list_changed(message: str) -> OpError:
    return OpError(
        "FORGET_NEXT_OUTDATED", message,
        "Call the search again with the same wordings and without `next`, then go on from the new list.",
    )


@dataclass(slots=True)
class _Clock:
    """Says when the search has to stop: the caller's time is spent, or the caller is gone."""

    spent: bool = False

    def __call__(self) -> bool:
        request_budget.checkpoint()
        budget = request_budget.current()
        self.spent = self.spent or (budget is not None and budget.remaining() <= _REPLY_RESERVE_SECONDS)
        return self.spent


def _find(vault_root: Path, wordings: Sequence[str], known: Sequence[str], mark: str | None, offset: int) -> dict[str, Any]:
    started = time.monotonic()
    clock = _Clock()
    words = Wordings(wordings)
    scan = Scan(words, clock)
    searched, helpers_here = folders.searched(vault_root)
    files = list(folders.walk(searched, clock))
    not_reached = 0
    for file in files:
        if clock():
            not_reached += not file.directory
            if not file.directory:
                scan.leave(file, folders.kind(file))
            continue
        scan.file(file)
    scan.finish()

    ties = Ties(scan.texts)
    named = [(number, ties.resolve(reference)) for number, reference in enumerate(known, 1)]
    known_texts = set().union(*(found for _number, found in named)) if named else set()
    to_read = _to_read(scan, ties, known_texts)
    if mark is not None and (offset > len(to_read) or mark != _mark(to_read, offset)):
        raise _list_changed("The texts to read have changed since the last part of the list.")
    part = to_read[offset : offset + reply.PART]
    _fill(scan, part)
    left = len(to_read) - offset - len(part)
    found, shown = reply.found_list(scan.places)

    listed: dict[str, Any] = {"texts": reply.read_list(part, shown if mark is None else []), "not_read": left}
    if left:
        listed["next"] = _mark(to_read, offset + len(part))
    diagnostics: dict[str, Any] = {
        "files_read": scan.files, "files_not_reached": not_reached, "stopped_early": clock.spent,
        "seconds": round(time.monotonic() - started, 1),
    }
    if mark is not None:
        said = f"Here are {len(part)} more linked texts to read. {left} are left after them."
        if clock.spent:
            said += " The search ran out of time, so linked texts can be missing from this list."
        said += " Nothing was removed."
        return {"summary": said, "to_read": listed, "nothing_removed": True, "diagnostics": diagnostics}

    answer: dict[str, Any] = {
        "summary": reply.summary(
            len(found), len(to_read), sum(scan.unchecked.values()), elsewhere=not helpers_here, stopped=clock.spent,
        ),
        "next_steps": reply.choosing_steps(more=left > 0),
        "strongest_answer": reply.STRONGEST_ANSWER,
        "notes": _notes(words, named, stopped=clock.spent),
        "found": found,
        "to_read": listed,
        "not_checked": reply.not_checked(scan.unchecked, elsewhere=not helpers_here),
    }
    diagnostics["places"] = [_reference(number, place) for number, place in enumerate(scan.places, 1)]
    diagnostics["not_checked_paths"] = [
        {"folder": label, "path": reply.clean(rel)} for label, rel in scan.unchecked_paths[: reply.PART]
    ]
    answer["diagnostics"] = diagnostics
    return answer


def _to_read(scan: Scan, ties: Ties, known: set[int]) -> list[reply.ToRead]:
    listed = []
    names_a_source: Callable = ties.names_a_source(ties.sources(known))
    for number, tie in ties.tied(known):
        text = scan.texts[number]
        item = reply.ToRead(text, tie)
        if text.lines:
            try:
                reading = scan.tied_lines(text.file, names_a_source)
            except Unchecked:
                scan.leave(text.file, text.kind)
                continue
            if not reading.parts:
                continue
            item.parts, item.lines_not_shown = reading.parts, reading.lines_not_shown
        listed.append(item)
    return listed


def _fill(scan: Scan, part: list[reply.ToRead]) -> None:
    """Read the texts of this part again. A page is only named, because the assistant reads it with its own tool."""
    for item in part:
        if item.parts or (item.text.kind == "page" and item.text.row is None):
            continue
        try:
            item.parts = scan.whole(item.text.file) if item.text.row is None else scan.row(item.text.row)
        except Unchecked:
            item.unread = True


def _mark(to_read: list[reply.ToRead], offset: int) -> str:
    """The place in the list to go on from, bound to the texts before it and to no word of them."""
    before = repr([address(item.text) for item in to_read[:offset]]).encode("utf-8", "surrogatepass")
    return f"{offset}:{hashlib.sha256(before).hexdigest()[:_NEXT_CHARS]}"


def _reference(number: int, place: Place) -> dict[str, Any]:
    reference: dict[str, Any] = {"number": number, "check": place.check}
    if place.row is not None:
        reference["table"] = place.row.table
        reference["row"] = [_key_part(value) for value in place.row.key]
    return reference


def _key_part(value: object) -> object:
    """A part of a row's key. A key that is written text can hold the words, so it is named by its digest."""
    if value is None or isinstance(value, int) or (isinstance(value, str) and databases.UUID_RE.fullmatch(value)):
        return value
    return f"sha256:{hashlib.sha256(repr(value).encode('utf-8', 'replace')).hexdigest()[:_NEXT_CHARS]}"


def _notes(words: Wordings, named: list[tuple[int, set[int]]], *, stopped: bool) -> list[str]:
    notes = [reply.NO_LINK]
    if words.short:
        numbers = ", ".join(map(str, words.short))
        notes.append(
            f"Wording {numbers} is very short, so it finds many places. Many of them can be other words that contain it, "
            "and files that are no text were not searched for it."
        )
    missing = [str(number) for number, found in named if not found]
    if missing:
        notes.append(f"Known page {', '.join(missing)} was not found. Check its reference or path.")
    if stopped:
        notes.append(
            "The search stopped early. The files that it did not reach are counted under not_checked. "
            "On the computer that keeps the memory, the same search on the command line has no time limit."
        )
    return notes
