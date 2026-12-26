"""A save and its proof share a transaction. The claim holds the token before that transaction starts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import save_protocol
from .cli_ops import OpError

OUTCOME, RESULT = "core.outcome.", "core.result."
SAVED, CANCELLED = "saved", "cancelled"
BY_PYTHON = '{"terminal": null, "intents": [], "by": "python"}'
# A missing outcome proves absence only while the writer still keeps every outcome.
CLAIM_SECONDS = 6 * 86_400.0
_KEPT_MS = 7 * 86_400_000
_INSERT = "INSERT INTO store_meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING"
_LATER_SAVE_LIMIT = 32


@dataclass(frozen=True)
class Settled:
    token: str
    saved: bool
    result: dict[str, Any] | None = None
    intents: list[dict[str, Any]] = field(default_factory=list)
    # For a rolled-back attempt: True if the same call landed later, None if a newer proof cannot be attributed.
    later: bool | None = False


def call_digest(scope: str, digest: str) -> str:
    """Identify a covered call across retry keys, within its intake caller scope."""
    return hashlib.sha256(f"{scope}\0{digest}".encode()).hexdigest()


def asked_at(token: str) -> float:
    return int(token[:12], 16) / 1000


def current(token: str | None, now: float) -> bool:
    """A missing outcome can decide a claim only before pruning can reach it."""
    return token is not None and asked_at(token) > now - CLAIM_SECONDS


def not_known() -> OpError:
    return OpError(
        "MUTATION_ACKNOWLEDGEMENT_PENDING",
        "The save's outcome is not known yet, because its store cannot be asked now.",
        "Send the same call again shortly.",
        details={"status": "uncertain", "committed": None},
    )


def settle(vault_root: Path, token: str, *, call: str | None = None) -> Settled:
    """Read both rows in a fresh snapshot after the claim owner has died."""
    from .vault_store import read

    try:
        with read.snapshot(vault_root, join_request=False) as view:
            found = dict(view.connection.execute("SELECT key, value FROM store_meta WHERE key IN (?, ?)",
                                                 (OUTCOME + token, RESULT + token)))
            outcome = found.get(OUTCOME + token)
            if outcome != SAVED:
                if outcome not in (None, CANCELLED) or RESULT + token in found:
                    raise ValueError("inconsistent save outcome")
                later = _later_save(view.connection, token, call) if call is not None else False
                return Settled(token, False, later=later)
        kept = json.loads(found.get(RESULT + token, BY_PYTHON))
        return Settled(token, True, kept["terminal"], kept["intents"])
    except Exception as error:  # noqa: BLE001 - a failed read must never authorise another write
        raise not_known() from error


def _later_save(tx: sqlite3.Connection, token: str, call: str) -> bool | None:
    """Check newer commits in the same snapshot. Legacy or truncated proof leaves the outcome open."""
    stamp = token[:12]
    later = tx.execute(
        "SELECT o.key, o.value, r.value FROM store_meta o "
        "LEFT JOIN store_meta r ON r.key = ? || substr(o.key, ?) "
        "WHERE o.key >= ? AND o.key < ? ORDER BY o.key DESC LIMIT ?",
        (RESULT, len(OUTCOME) + 1, OUTCOME + stamp, OUTCOME + "g", _LATER_SAVE_LIMIT + 1),
    ).fetchall()
    uncertain = len(later) > _LATER_SAVE_LIMIT
    for key, outcome, raw in later[:_LATER_SAVE_LIMIT]:
        if outcome != SAVED:
            continue
        try:
            marker = json.loads(raw).get("call_digest")
        except (AttributeError, TypeError, ValueError):
            marker = None
        if marker == call and key[len(OUTCOME):len(OUTCOME) + 12] > stamp:
            return True
        uncertain |= not isinstance(marker, str) or marker == call
    return None if uncertain else False


def forget(tx: sqlite3.Connection) -> None:
    """Match the core's age and rowid floors, limiting the catch-up after an idle week."""
    expired = f"{max(0, time.time_ns() // 1_000_000 - _KEPT_MS):012x}"
    for prefix, kept in ((OUTCOME, 6_000), (RESULT, 600)):
        tx.execute(
            "DELETE FROM store_meta WHERE rowid IN (SELECT rowid FROM store_meta WHERE key >= ? AND key < ? "
            "AND rowid <= (SELECT MAX(rowid) FROM store_meta) - ? LIMIT 32)",
            (prefix, prefix + expired, kept),
        )


@dataclass(frozen=True)
class Proof:
    token: str
    request_id: str
    receipt: str
    call: str | None = None

    def begin(self, tx: sqlite3.Connection) -> None:
        """Reserve the token with the first write, before the transaction can change any page or row."""
        if tx.execute(_INSERT, (OUTCOME + self.token, SAVED)).rowcount != 1:
            from . import writer_lease

            raise writer_lease._CommittedResultLost()

    def finish(self, tx: sqlite3.Connection, revision: int, leaf: dict[str, Any]) -> None:
        from .mutation_terminal import committed_terminal

        terminal = committed_terminal(leaf, request_id=self.request_id, receipt_id=self.receipt, idempotency_key=None)
        kept = {"terminal": terminal, "intents": [], "revision": revision, "by": "python"}
        if self.call is not None:
            kept["call_digest"] = self.call
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (RESULT + self.token, json.dumps(kept)))
        forget(tx)

    def page(self, tx: sqlite3.Connection, revision: int, path: str) -> None:
        from . import memory_refs

        raw, digest = tx.execute("SELECT frontmatter_json, sha256 FROM store_pages WHERE path = ?", (path,)).fetchone()
        fields = json.loads(raw) if raw else {}
        title = fields.get("title")
        self.finish(tx, revision, {
            "path": path, "after_hash": digest, "evermatter_id": memory_refs.read_identity(fields).id,
            "title": title if isinstance(title, str) else Path(path).stem,
        })

    def record(self, tx: sqlite3.Connection, receipt: dict[str, Any] | None) -> None:
        if receipt is None:
            # A refused append can commit a held candidate. That is not the requested row.
            tx.execute("DELETE FROM store_meta WHERE key = ?", (OUTCOME + self.token,))
            return
        revision, = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        # Field placements grow with the number of fields. The row receipt needs only its fixed fields.
        self.finish(tx, revision, {key: value for key, value in receipt.items() if key != "timeline"})


@dataclass
class _Serving:
    register: Callable[[str, Path], bool]
    request_id: str
    receipt: str
    command: str
    call: str | None
    token: str | None = None


_SERVING: ContextVar[_Serving | None] = ContextVar("evermatter_save_served", default=None)


@contextmanager
def serving(register: Callable[[str, Path], bool] | None, request_id: str, receipt: str | None,
            command: str, *, call: str | None = None) -> Iterator[None]:
    save = _Serving(register, request_id, receipt, command, call) if register and receipt else None
    bound = _SERVING.set(save)
    try:
        yield
    finally:
        _SERVING.reset(bound)


def prepare(root: Path, *, record: bool = False, requested: bool = False) -> Proof | None:
    """Bind the claim only for the requested store write. A preview or an earlier step proves nothing."""
    save = _SERVING.get()
    if save is None:
        return None
    from . import writer_lease

    if writer_lease.in_mutation_step() and not requested:
        return None
    if record:
        from .vault_store import mode

        if save.command != "record_memory" or not mode.store_mode_for_reads(root):
            return None
    elif save.command not in ("remember", "edit_memory", "observe_memory"):  # nosemgrep: ep-word-membership -- closed command ids
        return None
    if save.token is None:
        token = save_protocol.new_token()
        if not save.register(token, root):
            raise not_known()
        save.token = token
    return Proof(save.token, save.request_id, save.receipt, save.call)
