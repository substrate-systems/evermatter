"""The save core's saves as the audit finds them: their results in the store and their journals beside it.

It runs in the audit's own process (`save_audit_child`), on the private copy of the store. What cannot be read is skipped
and named, never guessed: one damaged value must not cost the night's other saves their check.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import save_settle
from .save_audit import NO_JOURNAL, Order, operation_of

_TOKEN = re.compile(r"[0-9a-f]{32}")
#: How many journals without an outcome are opened to see how far the store had come when they were written.
_OPENED = 20
#: What a damaged JSON value raises, whichever part of it is not as the core writes it.
_DAMAGED = (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError)


@dataclass(frozen=True)
class Save:
    """One save that the core committed, from its outcome and its result in the store and its private journal."""

    token: str
    #: The command that the journal names, or `NO_JOURNAL`.
    command: str
    #: The page that the reply names, every hash of it that the reply states, and the receipt of a saved row.
    path: str | None
    said: tuple[str, ...]
    leaf: dict[str, Any]
    #: The pages that it says it wrote.
    wrote: frozenset[str]
    #: The store's revision that its result states.
    revision: int | None
    #: The revision and the hash of each page that it replaced, as the journal kept them.
    replaced: dict[str, tuple[int, str]] = field(default_factory=dict)
    #: The old and the new path of each page that it moved, and the file in the bin that came or went with the page.
    moved: tuple[tuple[str, str], ...] = ()
    beside: str | None = None
    #: The hash of each file that it placed and that is no page, as the journal has it.
    originals: dict[str, str] = field(default_factory=dict)
    #: The pages of `wrote` that it made new.
    created: frozenset[str] = frozenset()
    #: The references of the pages that a recap is about, as the core settled them.
    about: tuple[str, ...] | None = None
    #: The revision and the hash of each page that kept every byte while its relations changed, or None where no journal says
    #: them. The store's trail has no row for such a page at the save's revision, and `wrote` leaves it out.
    kept: dict[str, tuple[int, str] | None] = field(default_factory=dict)

    @property
    def named(self) -> frozenset[str]:
        """Every path that its result names. A page that went to the bin is none that it says it wrote."""
        return self.wrote | {path for move in self.moved for path in move} | ({self.beside} - {None})

    @property
    def binned(self) -> bool:
        """Whether the file beside the page came with the save, so that the page went to the bin."""
        return self.beside is not None and any(self.beside.startswith(new) for _old, new in self.moved)

    @property
    def has_pages(self) -> bool:
        return bool(self.named or self.replaced)

    @property
    def is_row(self) -> bool:
        """Whether it saved a collection's row, which writes no page. A reply that names a path without a page is about a
        file beside the store, such as an exported pack, of which the store holds nothing to judge."""
        return not self.has_pages and self.path is None


#: The history does not hold the text that the save replaced. Putting back what the history says would lose that text.
EARLIER_UNKEPT = "history.prior:value"


@dataclass
class Found:
    """What the store and the journals say of the core's saves."""

    #: The saves to judge now, and all that the store still answers for, both in the order of their tokens.
    window: list[Save] = field(default_factory=list)
    kept: list[Save] = field(default_factory=list)
    #: The saves of the window whose journal cannot say what they were, and why.
    unread: list[tuple[str, str]] = field(default_factory=list)
    #: The saves of which the store itself cannot say what they were, although the core writes that in the save's own commit.
    unsettled: list[tuple[str, str]] = field(default_factory=list)
    outcomes: dict[str, str] = field(default_factory=dict)
    #: Every token with a result, readable or not.
    results: set[str] = field(default_factory=set)
    #: How many saves of the window Python made after the core had been asked for them (`save_settle.turn`).
    by_python: int = 0


def is_token(name: str) -> bool:
    return _TOKEN.fullmatch(name) is not None


def made_ms(token: str) -> int:
    return int(token[:12], 16)


def _hashes(value: Any) -> Iterator[str]:
    """Each `after_hash` that a reply states."""
    if isinstance(value, dict):
        yield from (each for key, each in value.items() if key == "after_hash" and isinstance(each, str))
    if isinstance(value, (dict, list)):
        for each in value.values() if isinstance(value, dict) else value:
            yield from _hashes(each)


def _read_result(token: str, raw: bytes) -> Save | None:
    result = json.loads(raw.decode("utf-8"))
    if result.get("by") == "python":
        return None
    reply = result.get("terminal", result)
    leaf, revision = reply.get("leaf_result") or {}, result.get("revision")
    # The reply to a note that replaces another names both pages, and only its result says which one is new.
    path = reply.get("path") or (leaf.get("new_path") if isinstance(leaf, dict) else None)
    named = [intent["wrote"] for intent in result.get("intents", ()) if "wrote" in intent]
    wrote = {each for pages in named for each in pages} if named else {path} - {None}
    created = {path for intent in result.get("intents", ()) for path in intent.get("created", ())}
    about = next((tuple(intent["episode_recorded"]["about"]) for intent in result.get("intents", ()) if "episode_recorded" in intent), None)
    moved = tuple((old, new) for intent in result.get("intents", ()) for old, new in intent.get("moved", ()))
    beside = next((intent["beside"] for intent in result.get("intents", ()) if "beside" in intent), None)
    kept = [path for intent in result.get("intents", ()) for path in intent.get("kept", ())]
    texts = [*wrote, *kept, *created, *(about or ()), *(path for move in moved for path in move), *([] if beside is None else [beside])]
    if not (all(isinstance(each, str) for each in texts) and isinstance(leaf, dict) and type(revision) in (int, type(None))):
        raise ValueError("not a result of the save core")
    return Save(token, NO_JOURNAL, path, tuple(_hashes(reply)), leaf, frozenset(wrote) - {*kept}, revision, moved=moved,
                beside=beside, created=frozenset(created), about=about, kept=dict.fromkeys(kept))


def _lines(order: Order, token: str) -> list[dict[str, Any]]:
    """The last request in the journal and the pages after it.

    An attempt that saved nothing may have left its lines before those of the one that saved.
    """
    text = (Path(order.journals) / f"{token}.jsonl").read_text("utf-8")
    # Not `splitlines`: the core writes a line separator inside a text as it is.
    lines = [json.loads(line) for line in text.split("\n") if line]
    return lines[max(number for number, line in enumerate(lines) if "command" in line):]


def _with_journal(order: Order, save: Save, unread: list[tuple[str, str]]) -> Save:
    try:
        request, *pages = _lines(order, save.token)
        held = {line["path"]: (int(line["revision"]), hashlib.sha256(line["body"].encode()).hexdigest())
                for line in pages if "original" not in line}
        kept = {path: held.pop(path, None) for path in save.kept}
        return replace(save, command=str(request["command"]), replaced=held, kept=kept, originals={str(line["original"]): str(line["sha256"]) for line in pages if "original" in line})
    except FileNotFoundError:
        unread.append(("journal_missing", save.token))
    except (OSError, *_DAMAGED):
        unread.append(("journal_unreadable", save.token))
    return save


def request_of(order: Order, token: str) -> tuple[dict[str, Any], dict[str, str]]:
    """What the caller of a save asked for, and the text of each page that the save replaced."""
    request, *pages = _lines(order, token)
    return request["args"], {line["path"]: line["body"] for line in pages if "original" not in line}


def command_of(order: Order, token: str) -> str:
    try:
        return str(_lines(order, token)[0]["command"])
    except (OSError, *_DAMAGED):
        return NO_JOURNAL


def operation(order: Order, token: str) -> str:
    """The name under which the save counts for its proof (`save_audit.operation_of`), or `NO_JOURNAL`."""
    try:
        request = _lines(order, token)[0]
        return operation_of(str(request["command"]), request.get("args"))
    except (OSError, *_DAMAGED):
        return NO_JOURNAL


def read(conn: sqlite3.Connection, order: Order) -> Found:
    """The core's saves that the store answers for. Those that an earlier audit did not reach are judged with the window's."""
    found, first = Found(), set(order.first_saves)
    found.outcomes = dict(conn.execute(
        "SELECT substr(key, ?), value FROM store_meta WHERE key GLOB ?",
        (len(save_settle.OUTCOME) + 1, f"{save_settle.OUTCOME}*"),
    ))
    for token, raw in conn.execute(
        "SELECT substr(key, ?), CAST(value AS BLOB) FROM store_meta WHERE key GLOB ? ORDER BY key",
        (len(save_settle.RESULT) + 1, f"{save_settle.RESULT}*"),
    ):
        found.results.add(token)
        if token in order.without:
            continue
        if not is_token(token):
            found.unsettled.append(("result_unreadable", token))
            continue
        made = made_ms(token)
        # A save of a clock that ran ahead is complete, however young its token says that it is.
        is_due = token in first or order.since_ms <= made < order.until_ms or made >= order.ahead_ms
        if not is_due and not order.kept_ms <= made < order.until_ms:
            continue
        if found.outcomes.get(token) != save_settle.SAVED:
            found.unsettled.append(("outcome_not_saved", token))
            continue
        try:
            save = _read_result(token, raw)
        except _DAMAGED:
            found.unsettled.append(("result_unreadable", token))
            continue
        if save is None:
            found.by_python += is_due
            continue
        if is_due:
            save = _with_journal(order, save, found.unread)
            found.window.append(save)
        found.kept.append(save)
    found.unread.extend(("carried_expired", token) for token in sorted(first - found.results))
    found.window.sort(key=lambda save: (save.token not in first, save.token))
    return found


def unanswered(order: Order, found: Found, revision: int) -> tuple[list[str], list[str], bool]:
    """The saves with a journal and no outcome, those with a saved outcome and no result, and whether one of the first
    kind had replaced a page at a revision that the store has not reached.

    A core that is killed before its commit leaves a journal without an outcome too, until its caller asks again, so such
    a journal is a possible lost save. Only a revision ahead of the store proves that the store is an older one.
    """
    lost, silent = [], []
    try:
        with os.scandir(order.journals) as entries:
            for entry in entries:
                token, suffix = os.path.splitext(entry.name)
                if suffix != ".jsonl" or not is_token(token):
                    continue
                if not (order.kept_ms <= made_ms(token) < order.until_ms or made_ms(token) >= order.ahead_ms):
                    continue
                outcome = found.outcomes.get(token)
                if outcome is None:
                    lost.append(token)
                elif outcome == save_settle.SAVED and token not in found.results:
                    silent.append(token)
    except FileNotFoundError:
        pass  # each save that has a result is then named for its missing journal
    except OSError:
        found.unread.append(("journals_unreadable", ""))
    lost.sort(reverse=True)

    def ahead(token: str) -> bool:
        try:
            return any(line["revision"] > revision for line in _lines(order, token)[1:] if "original" not in line)
        except (OSError, *_DAMAGED):
            return False

    return lost, sorted(silent), any(map(ahead, lost[:_OPENED]))
