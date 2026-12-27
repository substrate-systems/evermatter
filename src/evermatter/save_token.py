"""Give each attempt of a save one token, and let the transaction that holds the save say `saved` for it.

The claim names the token before the transaction begins (`reserve`), and the transaction writes
`core.outcome.<token>` with the page or the row (`prove`). So a process that dies at any point leaves a claim whose
store knows the answer, and the next call with the same key asks for it (`save_settle.settle`).

An attempt has one token:

* A save whose whole effect is one transaction gets one here (`whole`). Any other save that the save core was never
  asked for has none, and its claim is judged as before.
* A save that the core gave back keeps the core's token, which is still open. If the core has saved it all the same,
  the transaction here rolls back.
* A token that the store holds as `cancelled` is spent. Nothing turns it into `saved`, so the claim names a new one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from . import save_settle

if TYPE_CHECKING:
    from .writer_lease import IdempotencyStore, _ExecutionAttempt


@dataclass
class _Serving:
    claims: IdempotencyStore
    key: str
    attempt: _ExecutionAttempt
    #: Whether one transaction holds the whole effect of the command that runs.
    is_whole: bool = False
    #: The token for which a transaction of this attempt wrote `saved`. Its later transactions find that row.
    proven: str | None = None


_SERVING: ContextVar[_Serving | None] = ContextVar("evermatter_save_attempt", default=None)


@contextmanager
def serving(claims: IdempotencyStore, key: str, attempt: _ExecutionAttempt) -> Iterator[None]:
    """Bind the claimed ``attempt`` to the save that runs in the body. A save inside it has an attempt of its own."""
    bound = _SERVING.set(_Serving(claims, key, attempt))
    try:
        yield
    finally:
        _SERVING.reset(bound)


def whole() -> None:
    """Say that one transaction holds the whole effect of the command that runs, so that its row proves the save."""
    save = _SERVING.get()
    if save is not None:
        save.is_whole = True


def reserve() -> None:
    """Have the claim name the token of the transaction that comes next. Raises when it cannot, and nothing is saved.

    Call it before the transaction begins: the claims file is never written under the store's write lock.
    """
    save = _SERVING.get()
    if save is None:
        return
    from . import save_protocol, writer_lease

    if save.attempt.core_token is None:
        if writer_lease.in_mutation_step():
            save.is_whole = False  # an earlier transaction of the same command
        if not save.is_whole:
            return
    elif not save.attempt.core_ended:
        return
    save.claims.name_token(save.key, save.attempt, save_protocol.new_token())


def prove(tx: sqlite3.Connection, *, requested: bool = False) -> None:
    """Write `saved` for this attempt's token in the open transaction that holds its page or its row.

    An earlier step of the command does not count unless it is ``requested``: `writer_lease.mutation_step` explains
    the two. A save without a token pays one context lookup.
    """
    save = _SERVING.get()
    if save is None or (token := save.attempt.core_token) is None:
        return
    from . import writer_lease

    if writer_lease.in_mutation_step() and not requested:
        return
    if not tx.in_transaction:
        # An earlier error ended the transaction. This row would be saved alone and speak for a save that is not there.
        raise writer_lease.CommitUnconfirmed()
    if not save.attempt.core_ended:
        if tx.execute(
            "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
            (save_settle.OUTCOME + token, save_settle.SAVED),
        ).rowcount == 1:
            save.proven = token
            if save.attempt.core_asked:
                # The core's journal of its own attempt may lie beside the store, and the daily audit looks for a result.
                tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING",
                           (save_settle.RESULT + token, save_settle.BY_PYTHON))
            return
        (stands,) = tx.execute("SELECT value FROM store_meta WHERE key = ?", (save_settle.OUTCOME + token,)).fetchone()
        if stands == save_settle.SAVED:
            if save.proven == token:
                return
            # Someone else saved it. This transaction rolls back, and the claim keeps the token for the next retry.
            raise writer_lease.committed_result_lost()
    # The save was given up under this token, so it may no longer land. The caller's retry gets a new one.
    raise save_settle.not_known()
