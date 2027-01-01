"""How the candidate's twin differs from Python's after one step, each difference in a class.

A row, a file or a reply field that differs carries its own class (`evermatter.stored_rows`). Five classes say what a
difference costs, and any of them blocks the switch by itself. `governance` and `truth` are the read oracle's own,
taken over the reply:

- `lost`: a text or an append-only row that was stored before the step, that Python keeps and the candidate does not.
- `unproved`: the candidate's reply says saved and its store holds no proof of it, or a page of it changed and
  no audit row says so.
- `twice`: the step adds a text more often than Python does.

A difference belongs to the step that made it. When the two twins already differed in a value, a later step that leaves
it, or that moves it in both twins the same way, is `carried`: counted, never classed, because the first difference has
blocked the switch already. A later step that moves it apart by more, or by something else, made a difference of its own.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from evermatter import reply_judge, stored_rows
from evermatter.reply_judge import Diff
from evermatter.stored_rows import (
    STORE,
    UNPROVED,
    Address,
    Declared,
    Field,
    Row,
    Rows,
    Verdict,
    row_diffs,
    show,
    strings,
    unproved,
)

from .declared import NORMALISED, ROLE_PAGES
from .image import FILE, fields, signed_apart, taken_apart
from .parts import whole

_WAITING = re.compile(r"(/\.exomem-pending-)[0-9a-f]{32}\Z")

LOST = "lost"
TWICE = "twice"
BLOCKING = (*reply_judge.BLOCKING, LOST, UNPROVED, TWICE)


@dataclass
class Twin(stored_rows.Twin):
    """One twin's stored state, with the files beside the store."""

    append_only: frozenset[str] = frozenset()
    declared: Mapping[Field, Declared] = field(default_factory=lambda: NORMALISED)

    def advance(self, changed: Mapping[Address, Row | None]) -> None:
        """Apply one step's changes; ``before`` then holds the earlier value of each changed row."""
        self.before = {address: self.rows.get(address) for address in changed}
        for address, row in changed.items():
            if row is None:
                self.rows.pop(address, None)
            else:
                self.rows[address] = whole(row, self.before[address])

    def named(self, address: Address, row: Row | None) -> dict[str, Any]:
        values = {} if row is None else signed_apart(fields(self.columns[address.sink, address.table], row))
        if row and (address.sink, address.table) == ROLE_PAGES[:2] and address.key[0] == "pages":
            payload = values["payload"]
            try:
                page = json.loads(payload)
            except (TypeError, ValueError):
                return values
            gen = page.get("generation") if isinstance(page, dict) else None
            # Only a stat tuple has five fields. A store generation has the page size in slot one.
            if (isinstance(gen, list) and len(gen) == 5 and all(type(n) is int for n in gen)
                    and json.dumps(page, separators=(",", ":")) == payload):
                for index in (1, 4):
                    values[f"payload.generation.{index}"], gen[index] = gen[index], None
                values["payload"] = json.dumps(page, separators=(",", ":"))
            return values
        if (address.sink, address.table) == (STORE, "store_audit") and isinstance(values.get("from_path"), str):
            # A file waits under a random name before it takes its place. A save that is tried again draws another one.
            values["from_path"] = _WAITING.sub(r"\1*", values["from_path"])
        # Equal bytes say more than equal fields, so a value is opened only where a field of one is declared.
        return values if self.declared is NORMALISED else taken_apart(values, is_file=address.table == FILE)


def _row_diffs(python: Twin, candidate: Twin, address: Address, verdict: Verdict) -> None:
    place = address.table if address.sink == STORE else f"{address.sink}/{address.table}"
    row_diffs(python, candidate, address, verdict, address.sink if address.table == FILE else place)


def _texts(twin: Twin, address: Address, row: Row | None) -> Iterator[Any]:
    """What a stored row keeps, in units that can turn up elsewhere: whole texts, their lines, and append-only rows.

    A history entry holds the page that it replaced as a string inside JSON, so a JSON text is opened: the earlier
    page then counts as kept, whole and line by line.
    """
    if row is None:
        return
    if address.sink == STORE and address.table in twin.append_only:
        yield address.table, address.key, row
        return
    body = twin.named(address, row).get("body") if address.sink == STORE else None
    path = str(address.key[0])
    if address.sink == "vault" and Address(STORE, "store_pages", (path,)) not in twin.rows:
        body = row[0]
    if not isinstance(body, (bytes, str)):
        return
    raw = body.encode() if isinstance(body, str) else body
    try:
        text = raw.decode("utf-8")
        whole = list(strings(json.loads(text))) if path.endswith(".json") else [text]
    except ValueError:
        yield "bytes", hashlib.sha256(raw).hexdigest()
        return
    for item in whole:
        yield item
        yield from (line for line in item.splitlines() if line.strip() and line != item)


def _movement(twin: Twin, other: Twin) -> Counter[Any]:
    """How many more, or fewer, copies of each text the twin keeps since the step.

    A place where the twins already differed before the step is carried, so it does not count here.
    """
    moved: Counter[Any] = Counter()
    for address, before in twin.before.items():
        if before == other.earlier(address):
            moved.update(_texts(twin, address, twin.rows.get(address)))
            moved.subtract(_texts(twin, address, before))
    return moved


def _named_text(unit: Any) -> str:
    if isinstance(unit, tuple):
        return f"the kept file with sha256 {unit[1]}" if unit[0] == "bytes" else f"the {unit[0]} row {show(unit[1])}"
    return f"the {'text' if chr(10) in unit else 'line'} {show(unit)}"


def lost(python: Twin, candidate: Twin) -> list[Diff]:
    """Each text that the candidate drops and Python keeps."""
    ours, theirs = _movement(python, candidate), _movement(candidate, python)
    return [
        Diff(LOST, f"{_named_text(unit)} was stored before the step, and the candidate keeps {-count} fewer")
        for unit, count in theirs.items() if count < 0 and count < min(ours[unit], 0)
    ]


def twice(python: Twin, candidate: Twin) -> list[Diff]:
    """Each text that the step adds and that the candidate adds more often than Python."""
    ours, theirs = _movement(python, candidate), _movement(candidate, python)
    return [
        Diff(TWICE, f"{_named_text(unit)} is stored {theirs[unit]} times by this step, by Python {count} times")
        for unit, count in ours.items() if count > 0 and theirs[unit] > count
    ]


def _sorted(verdict: Verdict) -> Verdict:
    order = {cls: rank for rank, cls in enumerate(BLOCKING)}
    verdict.diffs.sort(key=lambda diff: (order.get(diff.cls, len(order)), diff.cls))
    return verdict


def filled(reference: Mapping[str, Any], candidate: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Both recorded twins, each with the opening of the rows that the other one alone changed.

    A captured run tells the opening of the rows that it touched. A row that only one twin touched has no opening in the
    other one. It would count as a row that is not there at all, and no declared field of it could be held to its rule.
    Both twins were copied from one vault, so the row is there and stands as the other twin found it.
    """
    twins = dict(reference), dict(candidate)
    if all(twin.get("opening_of_the_touched") for twin in twins):
        for twin, other in ((twins[0], candidate), (twins[1], reference)):
            twin.update((name, {**other[name], **twin[name]}) for name in ("opening", "columns"))
    return twins


def opened(python: Twin, candidate: Twin, ours: Rows, theirs: Rows) -> Verdict:
    """Give both twins the state that they start from, and compare it: they were copied from one vault."""
    verdict = Verdict()
    python.rows, candidate.rows = dict(ours), dict(theirs)
    # Nothing came before, so that no difference counts as carried.
    python.before, candidate.before = dict.fromkeys(ours), dict.fromkeys(theirs)
    for address in dict.fromkeys((*ours, *theirs)):
        _row_diffs(python, candidate, address, verdict)
    return _sorted(verdict)


def judge(python: Twin, candidate: Twin, ours: Mapping[str, Any], theirs: Mapping[str, Any]) -> Verdict:
    """Move both twins on by one step and compare them. ``ours`` and ``theirs`` are the two recorded steps."""
    verdict = Verdict()
    python.advance(ours["changed"])
    candidate.advance(theirs["changed"])
    verdict.diffs += reply_judge.classify(
        {"reply": ours["reply"], "intents": {}}, {"reply": theirs["reply"], "intents": {}, "records": []},
    )
    if ours["error"] != theirs["error"]:
        verdict.diffs.append(Diff("$.error:value", f"python {ours['error']} / candidate {theirs['error']}"))
    verdict.diffs += lost(python, candidate) + twice(python, candidate)
    verdict.diffs += unproved(candidate, theirs["reply"], claims=theirs["claims"])
    for address in dict.fromkeys((*ours["changed"], *theirs["changed"])):
        _row_diffs(python, candidate, address, verdict)
    return _sorted(verdict)
