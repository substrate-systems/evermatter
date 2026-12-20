"""The shape of a caption supplier's answers, and the bounds the broker holds every answer to.

An adapter turns one part of a canonical item into the supplier's endpoint and query. It maps the
supplier's reply to a `SupplierAnswer` in the part states that a personal save uses. The broker
sends the request through `supplier_transport`, which bounds the reply's bytes. `bounded` then
checks the answer before it reaches the credit ledger, the public cache or the cell. Swapping the
supplier means a new adapter; the broker's route and ledger stay as they are.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol, get_args

from .supplier_transport import SupplierResponse

AnswerState = Literal["present", "unavailable", "failed"]


@dataclass(frozen=True, slots=True)
class SupplierRequest:
    """An origin path and query on the supplier's one configured origin."""

    endpoint: str
    query: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class SupplierAnswer:
    """One supplier reply for one page of one part.

    `unavailable` means the supplier confirmed an absence, such as a public video without a caption
    track. A private, restricted or unexplained gap is `failed`, with its own `reason`.
    """

    state: AnswerState
    #: For `failed`: a short token that names why, such as `restricted` or `unknown`. The cell words it.
    reason: str | None = None
    #: For `present`: this page as a trimmed, serialized document. The adapter drops credentials,
    #: expiring media addresses and every field the cell does not file.
    payload: bytes = b""
    #: The supplier's cursor for the next page of this part. The broker keeps it; a cell never sees it.
    next_cursor: str | None = None
    #: The charge that the reply's receipt confirms, or None when the reply proves no charge.
    charge: int | None = None
    receipt: str | None = None
    #: A balance reported with the reply. It can only lower the broker's balance bound.
    balance: int | None = None
    #: When positive public proof for this exact page expires (epoch seconds), or None without proof.
    public_until: float | None = None


class SupplierAdapter(Protocol):
    """One supplier's wire format. An adapter answers `failed` for a reply it cannot map; it never raises."""

    def request(self, part: str, item: str, *, thread: str | None, cursor: str | None) -> SupplierRequest: ...

    def answer(self, part: str, response: SupplierResponse) -> SupplierAnswer: ...

    def balance_request(self) -> SupplierRequest: ...

    def balance(self, response: SupplierResponse) -> int | None: ...


def _token(value: object, max_bytes: int) -> bool:
    return isinstance(value, str) and 0 < len(value) <= max_bytes and value.isascii() and value.isprintable()


def _amount(value: object) -> bool:
    return value is None or (type(value) is int and 0 <= value <= (1 << 63) - 1)


def bounded(answer: object, *, max_bytes: int, max_token_bytes: int) -> SupplierAnswer | None:
    """Return the answer when its shape and sizes hold. None means the reply proves nothing."""
    if type(answer) is not SupplierAnswer or answer.state not in get_args(AnswerState):
        return None
    present = answer.state == "present"
    failed = answer.state == "failed"
    if (
        type(answer.payload) is not bytes
        or bool(answer.payload) != present
        or len(answer.payload) > max_bytes
        # A reason is a token the cell maps to a sentence, never supplier prose.
        or (answer.reason is not None) != failed
        or (failed and not (_token(answer.reason, max_token_bytes) and answer.reason.isidentifier()))
        or (answer.next_cursor is not None and not (present and _token(answer.next_cursor, max_token_bytes)))
        or (answer.receipt is not None and not _token(answer.receipt, max_token_bytes))
        or not _amount(answer.charge)
        or not _amount(answer.balance)
    ):
        return None
    if answer.public_until is not None and not (
        present and type(answer.public_until) in (int, float) and math.isfinite(answer.public_until)
    ):
        return None
    return answer
