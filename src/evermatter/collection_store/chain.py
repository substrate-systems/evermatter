"""Store-wide chain verification and head comparison (design §16 A3, A4).

A fork is "same ``commit_seq``, different head" or "my head is not an ancestor
of yours". Ancestry is decided by ``txns.store_head_hash`` and
``commit_seq``; ``txn_id`` integers collide across forks and never decide it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from .. import call_spans
from . import schema, tokens


class StoreChainError(RuntimeError):
    """A recorded head does not derive from its predecessor."""

    def __init__(self, commit_seq: int, reason: str) -> None:
        super().__init__(f"store chain is broken at commit_seq {commit_seq}: {reason}")
        self.commit_seq = commit_seq
        self.reason = reason


def recorded_head(conn: sqlite3.Connection) -> tuple[int, str | None]:
    """The store head recorded in ``store_meta``: ``(commit_seq, head_hash)``."""
    rows = dict(
        conn.execute(
            "SELECT key, value FROM store_meta WHERE key IN (?, ?)",
            (schema.META_COMMIT_SEQ, schema.META_STORE_HEAD_HASH),
        ).fetchall()
    )
    return int(rows.get(schema.META_COMMIT_SEQ, "0")), rows.get(schema.META_STORE_HEAD_HASH)


@call_spans.timed("collection_store.chain_verify")
def verify_store_chain(conn: sqlite3.Connection, *, check=None) -> tuple[int, str | None]:
    """Recompute every head from genesis and return the verified head.

    Raises :class:`StoreChainError` naming the first ``commit_seq`` whose
    recorded head is not derived from its predecessor, or when the recorded
    ``store_meta`` head disagrees with the last transaction.
    """
    return verify_store_chain_range(conn, 0, None, check=check)


#: The head that this hold of the vault boundary proved from genesis, as a one-entry list, or None outside a hold.
_PROVED: ContextVar[list[tuple[int, str | None]] | None] = ContextVar("evermatter_proved_chain_head", default=None)


@contextmanager
def proved_once() -> Iterator[None]:
    """Prove the chain from genesis once in this block, for a caller that holds the vault boundary throughout.

    No other writer can commit during that hold, so ``verify_held_chain`` checks only what follows the head
    that the block proved itself. A block starts with nothing proved, also inside another one.
    """
    token = _PROVED.set([(0, None)])
    try:
        yield
    finally:
        _PROVED.reset(token)


@call_spans.timed("collection_store.chain_verify")
def verify_held_chain(conn: sqlite3.Connection) -> tuple[int, str | None]:
    """``verify_store_chain`` of the vault's live store, from the head that ``proved_once`` already proved.

    Outside such a block it recomputes every head.
    """
    proved = _PROVED.get()
    if proved is None:
        return verify_store_chain_range(conn, 0, None)
    proved[0] = verify_store_chain_range(conn, *proved[0])
    return proved[0]


def verify_store_chain_range(
    conn: sqlite3.Connection, base_seq: int, base_head: str | None, *, check=None
) -> tuple[int, str | None]:
    """Recompute every head after a head the caller already verified, and return the verified head.

    ``(base_seq, base_head)`` is that head; ``(0, None)`` is genesis. The store must still record it
    at ``base_seq``. Each later head must derive from its predecessor, and ``store_meta`` must name the
    last one, as :func:`verify_store_chain` checks from genesis. The cost grows with the transactions
    after the base, not with the store.
    """
    if base_seq:
        row = conn.execute(
            "SELECT store_head_hash FROM txns WHERE commit_seq = ?", (base_seq,)
        ).fetchone()
        if row is None or row[0] != base_head:
            raise StoreChainError(base_seq, "the base head is not this store's")
    previous = base_head
    expected_seq = base_seq
    for commit_seq, event_hash, head in conn.execute(
        "SELECT commit_seq, event_hash, store_head_hash FROM txns WHERE commit_seq > ? "
        "ORDER BY commit_seq",
        (base_seq,),
    ):
        if check is not None:
            check()
        expected_seq += 1
        if commit_seq != expected_seq:
            raise StoreChainError(expected_seq, "sequence gap")
        try:
            derived = tokens.store_head_hash(previous, commit_seq, event_hash)
        except ValueError as error:
            raise StoreChainError(commit_seq, "malformed hash") from error
        if derived != head:
            raise StoreChainError(commit_seq, "head is not derived from its predecessor")
        previous = head
    if recorded_head(conn) != (expected_seq, previous):
        raise StoreChainError(expected_seq, "store_meta head disagrees with txns")
    return expected_seq, previous


def head_relation(conn: sqlite3.Connection, commit_seq: int, head_hash: str) -> str:
    """How a head reported elsewhere relates to this store.

    - ``"same"``: it is this store's current head;
    - ``"ancestor"``: this store contains it and has moved on;
    - ``"ahead"``: it is past this store's head, so only the other side can
      decide whether this head is its ancestor;
    - ``"fork"``: this store has a different head at that sequence.
    """
    local_seq, local_head = recorded_head(conn)
    if commit_seq > local_seq:
        return "ahead"
    if commit_seq == local_seq:
        return "same" if head_hash == local_head else "fork"
    row = conn.execute(
        "SELECT store_head_hash FROM txns WHERE commit_seq = ?", (commit_seq,)
    ).fetchone()
    if row is not None and row[0] == head_hash:
        return "ancestor"
    return "fork"
