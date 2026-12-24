"""Stored replies for repeated requests: the identity stays, the text goes.

A repeat of a save finds its stored reply by key and digest and runs nothing. Deleting the reply would let that
repeat save a second time, so only the texts inside it are replaced. The secret that proves its commit has a column of
its own, which no removal reads.

Memories of one computer can share the store. A reply that names another memory is left. One that names none, beside
other memories, is cleaned only when the call marks ``SHARED``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import pickle
import sqlite3
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any, Literal, NamedTuple

from .. import capture_attempts, source_result_custody, state_paths, write_intake, writer_lease
from ..cli_ops import OpError
from . import compaction
from .progress import Progress
from .report import KEPT_LETTERS, KEPT_UNSHOWN, Outcome
from .wordings import Wordings

log = logging.getLogger(__name__)

PLACE = "stored_replies"
#: The mark by which the person has the replies cleaned that may belong to another memory of this computer.
SHARED = "stored_replies:shared"
#: A claim in one of these states is a save under way: its owner still writes the row.
UNDER_WAY = "('pending', 'reserved', 'executing')"

Kind = Literal["mutation", "capture"]


class _Reply(NamedTuple):
    kind: Kind
    key: str
    state: str
    payload: bytes | str
    memory: str | None
    #: Its content without the types that it was stored with; None when it cannot be read.
    texts: Any = None


class _NotReplaced(Exception):
    """The reply decides whether a repeat runs, and its text cannot go without changing that."""


#: What leaves one reply as it was: its text decides something, it cannot be read, another writer was first, or its
#: Source is being erased.
_LEFT = (_NotReplaced, ValueError, pickle.UnpicklingError, sqlite3.OperationalError, OpError,
         source_result_custody.PublicationChanged)


def store() -> writer_lease.IdempotencyStore:
    return writer_lease.active_manager().idempotency


def saves_under_way(root: Path, wordings: Wordings) -> int:
    """How many saves into this memory that run now carry a wording in what they were asked to save."""
    with store()._connect() as conn:  # noqa: SLF001
        rows = conn.execute(
            f"SELECT arguments FROM mutations WHERE state IN {UNDER_WAY} AND arguments IS NOT NULL "
            "AND (receipt_root IS NULL OR receipt_root = ?)", (str(root.resolve(strict=False)),)
        ).fetchall()
    return sum(wordings.holds(row[0]) for row in rows)


def clean(root: Path, wordings: Wordings, *, marked: Collection[str] = (), progress: Progress) -> list[Outcome]:
    """Replace the texts of every stored reply of this memory that a wording stands in. The caller holds the write
    boundary."""
    ledger = store()
    own = _names_of(root)
    mine = own if other_memories(root) and SHARED not in marked else own | {None}
    everything = _holding(ledger, wordings)
    found = [reply for reply in everything if reply.memory in mine and _open(reply, wordings)]
    if found:
        with contextlib.closing(
            source_result_custody.ResultCustody(root, journal=ledger.source_results)
        ) as custody:
            for reply in (reply for reply in found if reply.texts is not None):
                _replace(ledger, custody, reply, wordings)
        everything = _holding(ledger, wordings)
    left = sum(reply.memory in mine and _open(reply, wordings) for reply in everything)
    letters = sum(reply.memory in mine and not _open(reply, wordings) for reply in everything)
    shared = sum(reply.memory is None and None not in mine for reply in everything)
    others = sum(reply.memory is not None and reply.memory not in own for reply in everything)
    outcome = Outcome(PLACE, "done") if not left else Outcome(
        PLACE, "open", f"{left} stored replies changed or cannot be read; call again")
    return [outcome, *(Outcome(place, "stays", f"{number} stored replies: {why}", letters_only=why == KEPT_LETTERS)
                       for place, number, why in (
                           (f"{PLACE}:letters", letters, KEPT_LETTERS),
                           (SHARED, shared, "they name no memory and this computer has several; mark this to clean "
                                            f"them; {KEPT_UNSHOWN}"),
                           (f"{PLACE}:others", others, "they belong to another memory of this computer; "
                                                       f"{KEPT_UNSHOWN}")) if number),
            *compaction.after_cut(ledger.path, PLACE, bool(found), progress)]


def other_memories(root: Path) -> bool:
    """Whether the state folders, or the counters beside the shared replies, show another memory of this computer."""
    states = state_paths.state_store_root()
    own = state_paths.vault_state_key(root)
    if states.is_dir() and any(
        entry.name != own and state_paths.is_vault_state_key(entry.name) for entry in states.iterdir()
    ):
        return True
    counter = writer_lease._commit_generation_path(writer_lease.active_manager().config.state_dir, root)  # noqa: SLF001
    return any(path != counter for path in counter.parent.glob("*.txt"))


def _names_of(root: Path) -> set[str | None]:
    """The ways in which a stored reply names this memory."""
    boundary = writer_lease.active_manager()._mutation_coordinator_for(root)  # noqa: SLF001
    return {str(root.resolve(strict=False)), write_intake._refusal_scope(root),  # noqa: SLF001
            capture_attempts._boundary_id(boundary)}  # noqa: SLF001


def _open(reply: _Reply, wordings: Wordings) -> bool:
    """Whether a wording still has to go; one that cannot be read may hold it as whole words."""
    return reply.texts is None or wordings.stand_in(reply.texts)


def _holding(ledger: writer_lease.IdempotencyStore, wordings: Wordings) -> list[_Reply]:
    with ledger._connect() as conn:  # noqa: SLF001
        rows: list[tuple[Any, ...]] = [
            *conn.execute("SELECT 'mutation', key, state, result, COALESCE(receipt_root, refusal_scope) FROM mutations "
                          f"WHERE result IS NOT NULL AND state NOT IN {UNDER_WAY}"),
        ]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'capture_attempts'").fetchone():  # Made at first use.
            rows += conn.execute(
                "SELECT 'capture', ticket, state, receipt, boundary_id FROM capture_attempts "
                "WHERE receipt IS NOT NULL").fetchall()
    replies = (_read(_Reply(*row)) for row in rows)
    return [reply for reply in replies if wordings.holds(reply.payload if reply.texts is None else reply.texts)]


def _read(reply: _Reply) -> _Reply:
    try:
        return reply._replace(texts=source_result_custody._tree(_codec(reply)[0](reply.payload)))  # noqa: SLF001
    except Exception:  # noqa: BLE001 - a stored object of an older release can fail in any way
        return reply


def _replace(
    ledger: writer_lease.IdempotencyStore, custody: source_result_custody.ResultCustody, reply: _Reply,
    wordings: Wordings,
) -> None:
    """Replace one reply, or leave it as it is; the caller reads the store again to see which stayed."""
    def change(value: Any) -> Any:
        return _without(value, wordings)

    try:
        with ledger._connect() as conn:  # noqa: SLF001
            bound = ledger.source_results.selected(conn, reply.kind, reply.key) is not None
        if bound:
            custody.rewrite(reply.kind, reply.key, change)
            return
        decode, encode = _codec(reply)
        new = encode(source_result_custody.with_texts(decode(reply.payload), change))
        _store(ledger, reply, new)
    except _LEFT as error:
        log.warning("a stored reply keeps its text (%s)", type(error).__name__)


def _without(value: Any, wordings: Wordings) -> Any:
    changed = wordings.redacted(value)
    if isinstance(value, Mapping):
        same = value.keys() == changed.keys() and all(
            value.get(field) == changed.get(field) for field in ("code", "committed", "status", "state")
        )
        if not same or writer_lease._write_effect(value) is not writer_lease._write_effect(changed):  # noqa: SLF001
            raise _NotReplaced
    return changed


def _codec(reply: _Reply) -> tuple[Callable[[Any], Any], Callable[[Any], bytes | str]]:
    if isinstance(reply.payload, str):
        return json.loads, lambda value: json.dumps(value, ensure_ascii=False)
    if reply.state in ("committed_failure", "refused"):
        return json.loads, lambda value: json.dumps(value, ensure_ascii=False).encode()
    return pickle.loads, pickle.dumps  # noqa: S301 - the ledger's own private runtime state


def _store(ledger: writer_lease.IdempotencyStore, reply: _Reply, new: bytes | str) -> None:
    """Only over the payload that was read: a reply that changed since then is read again by the next call."""
    table = ("mutations SET result = ? WHERE key = ? AND result IS ?" if reply.kind == "mutation"
             else "capture_attempts SET receipt = ? WHERE ticket = ? AND receipt IS ?")
    with ledger._connect() as conn:  # noqa: SLF001
        conn.execute(f"UPDATE {table}", (new, reply.key, reply.payload))
