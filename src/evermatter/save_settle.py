"""A save and its proof share a transaction. The claim holds the token before that transaction starts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import save_protocol
from .cli_ops import OpError

OUTCOME, RESULT = "core.outcome.", "core.result."
SAVED, CANCELLED = "saved", "cancelled"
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


def settle(vault_root: Path, token: str, *, now: float | None = None,
           call: str | None = None) -> Settled | None:
    """Fence a rollback and read its proof in the same store transaction."""
    from .collection_store import connection
    from .vault_store import mode

    recent = current(token, time.time() if now is None else now)
    try:
        # This runs under the claim lock on retry. Never wait for a store writer
        # that could itself need to record a claim or queued commit marker.
        uri = connection.store_path(vault_root).resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as tx, tx:
            tx.execute("BEGIN IMMEDIATE" if recent else "BEGIN")
            if tx.execute("SELECT mode FROM store_mode WHERE id = 1").fetchone() != (mode.STORE_MODE,):
                raise ValueError("the vault store is inactive")
            if recent:
                tx.execute(_INSERT, (OUTCOME + token, CANCELLED))
            found = dict(tx.execute("SELECT key, value FROM store_meta WHERE key IN (?, ?)",
                                    (OUTCOME + token, RESULT + token)))
            outcome = found.get(OUTCOME + token)
            raw = found.get(RESULT + token)
            if outcome != SAVED and not (outcome is None and raw is not None):
                if outcome not in (None, CANCELLED) or raw is not None:
                    raise ValueError("inconsistent save outcome")
                if outcome is None:
                    return None  # Age makes an absent row inconclusive.
                later = _later_save(tx, token, call) if call is not None else False
                return Settled(token, False, later=later)
            try:
                identity = _identity(json.loads(raw)) if raw is not None else None
            except (AttributeError, TypeError, ValueError):
                identity = None  # The outcome still proves the commit.
            return Settled(token, True, identity)
    except Exception as error:  # noqa: BLE001 - an unreadable store cannot authorise a write
        raise not_known() from error


def _identity(kept: dict[str, Any]) -> dict[str, Any] | None:
    """Read the fixed fields, including from earlier writers' replies."""
    terminal = kept.get("terminal")
    if isinstance(terminal, dict):
        leaf = terminal.get("leaf_result")
        if not isinstance(leaf, dict):
            return None
        return _record_identity(leaf) if leaf.get("collection_id") else _page_identity(leaf)
    if kept.get("kind") == "page":
        return _page_identity(kept)
    if kept.get("kind") == "record":
        return _record_identity(kept)
    return None


def _page_identity(leaf: dict[str, Any]) -> dict[str, Any]:
    from . import memory_refs

    page_id = leaf.get("page_id", leaf.get("evermatter_id"))
    unit_ref = leaf.get("unit_ref")
    # Older unit references can contain a vault path. Keep only a reference
    # whose parent is the stable identity of this page.
    parent, separator, unit = unit_ref.partition("#") if isinstance(unit_ref, str) else ("", "", "")
    if not (separator and unit and page_id and memory_refs.parse_memory_ref(parent) == page_id):
        unit_ref = None
    return {
        "kind": "page",
        "page_id": page_id,
        "page_version": leaf.get("page_version", leaf.get("after_hash")),
        "unit_ref": unit_ref,
    }


def _record_identity(leaf: dict[str, Any]) -> dict[str, Any]:
    return {
        "kind": "record",
        "collection_id": leaf.get("collection_id"),
        "item_key": leaf.get("item_key"),
        "row_version": leaf.get("row_version", leaf.get("after_item_hash")),
    }


def replay(vault_root: Path, identity: dict[str, Any]) -> dict[str, Any]:
    """Render a saved identity using the caller's current governed read."""
    import uuid

    from . import memory_refs, vault
    from .collection_store import preview, receipt_names, runtime
    from .governance import egress, policy
    from .mutation_terminal import as_replay, committed_terminal
    from .vault_store import read

    leaf: dict[str, Any] = {}
    summary = "Saved. The page cannot be shown now."
    if identity.get("kind") == "page" and isinstance(page_id := identity.get("page_id"), str):
        try:
            with policy.outside_request_policy_snapshot(), read.request_snapshot(vault_root, catch_up=False):
                path = egress.resolve_visible_identifier(vault_root, memory_refs.memory_ref(page_id))
                source, guard = vault.read_guarded_text(vault_root, vault_root / path)
                fields, body, _ = vault.parse_frontmatter(source)
                if memory_refs.read_identity(fields).id == page_id:
                    title = vault.resolve_display_title(fields, body, path)
                    candidate = {"path": path, "title": title, "evermatter_id": page_id,
                                 "after_hash": identity.get("page_version")}
                    if (guard.expected_content_hash == identity.get("page_version")
                            and isinstance(identity.get("unit_ref"), str)):
                        candidate["unit_ref"] = identity["unit_ref"]
                    guard.recheck(vault_root)
                    visible = egress.postfilter("read_memory", candidate, vault_root)
                    if (isinstance(visible, dict) and visible.get("path") == path
                            and isinstance(visible.get("title"), str)):
                        leaf, summary = visible, f"Already saved {visible['title']}."
        except Exception:  # noqa: BLE001 - unavailable and withheld have the same reply
            pass
    elif identity.get("kind") == "record":
        def details() -> tuple[str | None, str | None, str | None]:
            writer = preview.bound_writer(vault_root)
            if writer is None:
                return None, None, None
            return receipt_names.receipt_details(
                writer, identity["collection_id"], identity["item_key"], identity["row_version"],
            )

        summary = "Saved a record."
        try:
            with policy.outside_request_policy_snapshot():
                title, label, path = runtime.read_served(vault_root, details)
            if path:
                leaf = {"collection_id": identity["collection_id"], "item_key": identity["item_key"],
                        "after_item_hash": identity["row_version"], "path": path, "outcome": "replayed"}
                summary = f"Already saved {label or 'a record'}" + (f" in {title}." if title else ".")
        except Exception:  # noqa: BLE001 - a row that cannot be read is not named
            pass
    terminal = as_replay(committed_terminal(leaf, request_id=str(uuid.uuid4()), receipt_id=None, idempotency_key=None))
    terminal["_recovered_save_summary"] = summary
    return terminal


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
    for prefix in (OUTCOME, RESULT):
        tx.execute(
            "DELETE FROM store_meta WHERE rowid IN (SELECT rowid FROM store_meta WHERE key >= ? AND key < ? "
            "AND rowid <= (SELECT MAX(rowid) FROM store_meta) - ? LIMIT 32)",
            (prefix, prefix + expired, 2_000),
        )


@dataclass(frozen=True)
class Proof:
    token: str
    call: str | None = None

    def begin(self, tx: sqlite3.Connection) -> None:
        """Reserve the token with the first write, before the transaction can change any page or row."""
        if not current(self.token, time.time()):
            raise not_known()
        if tx.execute(_INSERT, (OUTCOME + self.token, SAVED)).rowcount != 1:
            from . import writer_lease

            if tx.execute("SELECT value FROM store_meta WHERE key = ?", (OUTCOME + self.token,)).fetchone() == (SAVED,):
                raise writer_lease._CommittedResultLost()
            raise not_known()

    def finish(self, tx: sqlite3.Connection, revision: int, identity: dict[str, Any]) -> None:
        kept = {**identity, "revision": revision, "by": "python", "call_digest": self.call}
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (RESULT + self.token, json.dumps(kept)))
        forget(tx)

    def page(self, tx: sqlite3.Connection, revision: int, path: str) -> None:
        from . import memory_refs

        raw, digest = tx.execute("SELECT frontmatter_json, sha256 FROM store_pages WHERE path = ?", (path,)).fetchone()
        fields = json.loads(raw) if raw else {}
        self.finish(tx, revision, _page_identity({
            "page_version": digest, "page_id": memory_refs.read_identity(fields).id, "unit_ref": _OBSERVATION.get(),
        }))

    def record(self, tx: sqlite3.Connection, receipt: dict[str, Any] | None) -> None:
        if receipt is None:
            # A refused append can commit a held candidate. That is not the requested row.
            tx.execute("DELETE FROM store_meta WHERE key = ?", (OUTCOME + self.token,))
            return
        revision, = tx.execute("SELECT revision FROM store_mode WHERE id = 1").fetchone()
        self.finish(tx, revision, _record_identity(receipt))


@dataclass
class _Serving:
    register: Callable[[str, Path], bool]
    command: str
    call: str | None
    token: str | None = None


_SERVING: ContextVar[_Serving | None] = ContextVar("evermatter_save_served", default=None)
_OBSERVATION: ContextVar[str | None] = ContextVar("evermatter_save_observation", default=None)


@contextmanager
def observation(unit_ref: str | None) -> Iterator[None]:
    bound = _OBSERVATION.set(unit_ref)
    try:
        yield
    finally:
        _OBSERVATION.reset(bound)


@contextmanager
def serving(register: Callable[[str, Path], bool] | None, receipt: str | None,
            command: str, *, call: str | None = None) -> Iterator[None]:
    save = _Serving(register, command, call) if register and receipt else None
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
    return Proof(save.token, save.call)
