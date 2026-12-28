"""Which pages the dreamer processes next. Never a filesystem walk.

Three sources, one work list (the store's `pending` table):

1. **Fast path.** When the stored checkpoint belongs to this process's freshness
   instance, `freshness.delta_since` gives the exact coalesced change set.
2. **Restart and overflow.** When the delta is incomplete, the live signature
   map (`freshness.live_entries`, one dict copy under the registry lock) is
   diffed against the persisted `seen` map. Signatures `(mtime_ns, ctime_ns,
   size)` do not depend on the process, so the diff is exact and a restart
   costs O(pages) dict comparisons and not one filesystem call.
3. **First enable, or a lost sidecar.** `seen` is empty, so the same diff marks
   every live page changed: the reseed. This backlog drains through the same table
   in sorted path order, behind the pages that changed since, so it is resumable.

The freshness checkpoint captured before a diff (or the delta's target) is
held as `pending_checkpoint` and committed only once `pending` is empty, so the
stored checkpoint never claims coverage the worker has not reached.

In store mode the pages live in the store, and the file registry is neither fed
nor trusted (a promoted standby holds one that looks live and never moves). The
store answers the same three questions: `position` is its last audit row, the
changes since a position come from its audit log, and a page's signature is the
hash of its stored bytes. It is not the modification time, which the projector
rewrites without an audit row. When the log cannot name the changes, the diff
runs over the metadata of every stored page.

Neither a backlog nor a held page (`dreamer_families.Deferred`) stops discovery: each
tick first queues what changed after `pending_checkpoint`, ahead of the backlog.

Nothing here needs a consistent vault-wide snapshot. Each page's contribution
is recomputed from that page alone and keyed by its signature, so a write that
lands mid-pass changes that page's signature and puts it back on the delta.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

from . import access, dreamer_store, freshness
from .find_corpus import EXCLUDED_DIR_NAMES, EXCLUDED_DIR_PREFIXES, NAVIGATION_BASENAMES
from .kbdir import managed_split_parts

if TYPE_CHECKING:
    from .vault_store.read import PageMeta, StoreSnapshot

log = logging.getLogger(__name__)

SCOPE = "vault"

#: Starts the checkpoint instance of a store, and the signature of a stored page. A
#: registry instance is a bare hex id and a file signature is digits and colons.
_STORE_INSTANCE = "store:"
_STORE_SIG = "sha256:"
_HOLDER = "upkeep"


@dataclass(frozen=True)
class Work:
    """The next batch of vault-relative paths, or why there is none."""

    paths: list[str] = field(default_factory=list)
    reseeding: bool = False
    remaining: int = 0
    waiting: str | None = None


def _encode_checkpoint(value: freshness.FreshnessCheckpoint) -> list:
    return [
        value.instance_id,
        int(value.generation),
        list(value.triple) if value.triple is not None else None,
    ]


def _decode_checkpoint(value: object) -> freshness.FreshnessCheckpoint | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    instance, generation, triple = value
    try:
        parsed = tuple(triple) if isinstance(triple, list) and len(triple) == 3 else None
        return freshness.FreshnessCheckpoint(
            str(instance),
            int(generation),
            (int(parsed[0]), int(parsed[1]), str(parsed[2])) if parsed else None,
        )
    except (TypeError, ValueError):
        return None


def checkpoint(
    store: dreamer_store.DreamerStore, conn: sqlite3.Connection
) -> freshness.FreshnessCheckpoint | None:
    """The committed checkpoint: every change before it has been processed."""
    return _decode_checkpoint(store.get_meta(conn, "checkpoint"))


def eligible(vault_root: Path, rel_path: str) -> bool:
    """Indexable Markdown under the managed root, outside governance and trash."""
    rel = PurePosixPath(rel_path)
    if rel.suffix.lower() != ".md" or managed_split_parts(rel.parts) is None:
        return False
    if rel.name.casefold() in NAVIGATION_BASENAMES:
        return False
    for part in rel.parts[1:-1]:
        if part in EXCLUDED_DIR_NAMES or part.startswith(EXCLUDED_DIR_PREFIXES):
            return False
    return access.is_indexable(vault_root, rel_path)


def _relative(vault_root: Path, key: str) -> str | None:
    try:
        return Path(key).relative_to(vault_root).as_posix()
    except ValueError:
        return None


def advance_if_drained(store: dreamer_store.DreamerStore, conn: sqlite3.Connection) -> bool:
    """Commit the held checkpoint once nothing is pending. True when it moved."""
    if store.pending_count(conn):
        return False
    held = store.get_meta(conn, "pending_checkpoint")
    if held is None:
        return False
    store.set_meta(conn, "checkpoint", held)
    store.set_meta(conn, "pending_checkpoint", None)
    return True


# ----------------------------------------------------------------------
# the source of changes: the file registry, or the store
# ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PageState:
    """One live page: its signature as `seen` and the evidence record it, and its
    modification time, which serves only the settle time."""

    sig: str
    mtime_ns: int


def _in_store(vault_root: Path) -> bool:
    from .vault_store import mode

    return mode.store_mode_for_reads(vault_root)


def _store_position(view: StoreSnapshot) -> freshness.FreshnessCheckpoint:
    from .collection_store.views import store_identity

    identity = store_identity(view.connection)
    return freshness.FreshnessCheckpoint(
        f"{_STORE_INSTANCE}{identity['store_id']}:{identity['instance_id']}",
        view.audit_point(),
        None,
    )


def _stored_state(meta: PageMeta) -> PageState:
    return PageState(_STORE_SIG + meta.sha256, meta.mtime_ns)


def _file_state(signature: freshness.FileSignature) -> PageState:
    return PageState(str(dreamer_store.encode_sig(signature)), int(signature[0]))


def position(vault_root: Path) -> freshness.FreshnessCheckpoint | None:
    """Where the vault's changes stand now, or None when nothing can say. Never raises.

    It moves with every page change, and is cheap enough to poll.
    """
    from .vault_store import read

    vault_root = Path(vault_root)
    try:
        if _in_store(vault_root):
            with read.snapshot(vault_root, holder=_HOLDER) as view:
                return _store_position(view)
    except Exception:  # noqa: BLE001 - a store that cannot be read gives no position
        log.debug("dreamer: store position unreadable", exc_info=True)
        return None
    generation = freshness.generation(vault_root, SCOPE)
    if generation is None:
        return None
    return freshness.FreshnessCheckpoint(freshness.consumer_checkpoint_instance(), generation, None)


def one_view(vault_root: Path) -> AbstractContextManager[None]:
    """In store mode, one snapshot that every read of one page's work joins: the families
    then read the revision that the page's signature came from, and open no reader each."""
    from .vault_store import read

    if _in_store(vault_root):
        return read.request_snapshot(vault_root, holder=_HOLDER)
    return nullcontext()


def page_states(vault_root: Path, rel_paths: Iterable[str]) -> dict[str, PageState] | None:
    """The state of each of these pages that is live now, or None when the file registry
    is not. An unreadable store raises: it never reads as a missing page."""
    from .vault_store import read

    vault_root = Path(vault_root)
    rels = list(rel_paths)
    if _in_store(vault_root):
        with read.snapshot(vault_root, holder=_HOLDER) as view:
            return {rel: _stored_state(meta) for rel, meta in view.page_metas(rels).items()}
    # Keyed the way the registry keys a page.
    found = freshness.live_signatures(vault_root, SCOPE, [vault_root / rel for rel in rels])
    if found is None:
        return None
    return {
        rel: _file_state(signature)
        for rel, signature in zip(rels, found, strict=True)
        if signature is not None
    }


def all_signatures(vault_root: Path) -> dict[str, str] | None:
    """Every live page's signature by its path, or None when the file registry is not live.

    An unreadable store raises, as in `page_states`.
    """
    from .vault_store import read

    vault_root = Path(vault_root)
    if _in_store(vault_root):
        with read.snapshot(vault_root, holder=_HOLDER) as view:
            return _stored_signatures(view)
    return _registry_signatures(vault_root)


def _stored_signatures(view: StoreSnapshot) -> dict[str, str]:
    return {meta.path: _stored_state(meta).sig for meta in view.pages()}


def _registry_signatures(vault_root: Path) -> dict[str, str] | None:
    entries = freshness.live_entries(vault_root, SCOPE)
    if entries is None:
        return None
    return {
        rel: _file_state(signature).sig
        for key, signature in entries.items()
        if (rel := _relative(vault_root, key)) is not None
    }


def live_signature(vault_root: Path, rel_path: str) -> str | None:
    """One page's live signature, or None when the page is gone."""
    state = (page_states(vault_root, [rel_path]) or {}).get(rel_path)
    return None if state is None else state.sig


def signature_to_process(vault_root: Path, rel_path: str) -> tuple[str | None, Literal["queued", "failed"] | None]:
    """`live_signature`, and why the store still owes the page's derived rows: they are queued, or their
    derivation failed. None when it owes none.

    Both come from one snapshot, so a page is never recorded at a signature whose rows
    the families could not read yet.
    """
    from .vault_store import derivation, read

    vault_root = Path(vault_root)
    if not _in_store(vault_root):
        return live_signature(vault_root, rel_path), None
    with read.snapshot(vault_root, holder=_HOLDER) as view:
        meta = view.page_meta(rel_path)
        owed: Literal["queued", "failed"] | None = None
        if derivation.pending_paths(view.connection, [rel_path]):
            failed = derivation.pending_paths(view.connection, [rel_path], failed_only=True)
            owed = "failed" if failed else "queued"
    return None if meta is None else _stored_state(meta).sig, owed


# ----------------------------------------------------------------------
# the work list
# ----------------------------------------------------------------------


def has_work(store: dreamer_store.DreamerStore, conn: sqlite3.Connection, vault_root: Path) -> bool:
    """Whether a tick would find anything to process. Read-only and O(1).

    False only when nothing is pending and the committed checkpoint is the
    vault's current position, so an idle poll writes nothing.
    """
    if store.pending_count(conn):
        return True
    held = checkpoint(store, conn)
    if held is None:
        return True
    current = position(vault_root)
    return current is None or held[:2] != current[:2]


def next_paths(
    store: dreamer_store.DreamerStore,
    conn: sqlite3.Connection,
    vault_root: Path,
    *,
    limit: int,
) -> Work:
    """Up to `limit` paths to process next. Call inside a store write transaction."""
    vault_root = Path(vault_root)
    current = position(vault_root)
    if current is None:
        return Work(waiting="freshness_unavailable")
    if not store.pending_count(conn):
        advance_if_drained(store, conn)
        store.set_meta(conn, "reseeding", None)
    # What the queue already covers. Past `checkpoint` while pages are held.
    covered = _decode_checkpoint(store.get_meta(conn, "pending_checkpoint")) or checkpoint(store, conn)
    # Read what changed also while a backlog drains, so a changed page does not wait for its end.
    if covered is None or covered[:2] != current[:2]:
        _queue_changes(store, conn, vault_root, covered)
    remaining = store.pending_count(conn)
    return Work(
        paths=store.pending_next(conn, limit),
        reseeding=bool(store.get_meta(conn, "reseeding")) and remaining > 0,
        remaining=remaining,
    )


def _source(value: freshness.FreshnessCheckpoint) -> str:
    """The store a checkpoint belongs to, or "" for the file registry.

    A registry instance is one process's, and its signatures outlive it, so two of
    them are one source.
    """
    return value.instance_id if value.instance_id.startswith(_STORE_INSTANCE) else ""


def _queue_changes(
    store: dreamer_store.DreamerStore,
    conn: sqlite3.Connection,
    vault_root: Path,
    covered: freshness.FreshnessCheckpoint | None,
) -> None:
    """Queue what changed after `covered`: from the source's own log, else by the full diff."""
    from .vault_store import read

    if _in_store(vault_root):
        with read.snapshot(vault_root, holder=_HOLDER) as view:
            to = _store_position(view)
            named = (
                view.pages_changed_since(covered.generation)
                if covered is not None and covered.instance_id == to.instance_id
                else None
            )
            if named is None:
                live = _stored_signatures(view)
            else:
                live = {
                    rel: _stored_state(meta).sig for rel, meta in view.page_metas(named[1]).items()
                }
                to = to._replace(generation=named[0])
        if named is None:
            _queue_diff(store, conn, vault_root, live, to, covered)
        else:
            _queue_named(store, conn, vault_root, named[1], live, to)
        return
    if covered is not None:
        delta = freshness.delta_since(vault_root, SCOPE, covered)
        if delta.complete:
            rels = {
                rel
                for key in (*delta.changed, *delta.deleted)
                if (rel := _relative(vault_root, key)) is not None
            }
            states = page_states(vault_root, rels) or {}
            live = {rel: state.sig for rel, state in states.items()}
            _queue_named(store, conn, vault_root, rels, live, delta.to)
            return
    captured = freshness.consumer_checkpoint(vault_root, SCOPE)
    registry = _registry_signatures(vault_root)
    if registry is not None:
        _queue_diff(store, conn, vault_root, registry, captured, covered)


def _queue_named(
    store: dreamer_store.DreamerStore,
    conn: sqlite3.Connection,
    vault_root: Path,
    rels: Iterable[str],
    live: dict[str, str],
    to: freshness.FreshnessCheckpoint,
) -> None:
    """Queue those of `rels` whose live signature is not the one they were processed at."""
    store.pending_add(conn, [
        rel
        for rel in sorted(rels)
        if (rel not in live or eligible(vault_root, rel))
        and live.get(rel) != store.seen_get(conn, rel)
    ], changed=True)
    _cover(store, conn, to)


def _queue_diff(
    store: dreamer_store.DreamerStore,
    conn: sqlite3.Connection,
    vault_root: Path,
    live: dict[str, str],
    to: freshness.FreshnessCheckpoint,
    covered: freshness.FreshnessCheckpoint | None,
) -> None:
    """Queue every page whose signature is not its recorded one, and each recorded page that is gone."""
    seen = store.seen_map(conn)
    live = {rel: sig for rel, sig in live.items() if eligible(vault_root, rel)}
    stored = to.instance_id.startswith(_STORE_INSTANCE)
    # With no checkpoint the recorded signatures say which source wrote them. With one they do
    # not: a held page keeps its old signature for as long as it is held.
    moved = (
        _source(covered) != _source(to)
        if covered is not None
        else any(sig.startswith(_STORE_SIG) != stored for sig in seen.values())
    )
    # Another source: what was recorded describes another vault state, so every page runs once.
    changed = [rel for rel, sig in live.items() if moved or seen.get(rel) != sig]
    if changed and (moved or not seen):
        store.set_meta(conn, "reseeding", True)
    gone = [rel for rel in seen if rel not in live]
    # What a reseed owes: every page at first, later the pages it queued and has not read. A page
    # that is neither recorded nor queued was made since.
    queued = store.pending_paths(conn)
    backlog = {
        rel
        for rel in changed
        if moved
        or (
            (covered is None or rel in queued)
            and (rel not in seen or seen[rel].startswith(_STORE_SIG) != stored)
        )
    }
    store.pending_add(conn, sorted(backlog))
    store.pending_add(conn, sorted({*changed, *gone} - backlog), changed=True)
    _cover(store, conn, to)


def _cover(
    store: dreamer_store.DreamerStore, conn: sqlite3.Connection, to: freshness.FreshnessCheckpoint
) -> None:
    """The queue now holds every change up to `to`: the checkpoint once nothing is pending."""
    store.set_meta(conn, "pending_checkpoint", _encode_checkpoint(to))
    advance_if_drained(store, conn)


_UNSET = object()


def mark_processed(
    store: dreamer_store.DreamerStore,
    conn: sqlite3.Connection,
    vault_root: Path,
    rel_path: str,
    signature: object = _UNSET,
) -> str | None:
    """Record one page as processed at the signature it was processed under.

    Pass the signature sampled BEFORE the page was read: a write that lands
    while it is processed then leaves `seen` older than the live map, and the
    next delta requeues the page. Omitted, the current live signature is used.
    Returns that signature, or None when the page is gone (its `seen` row is
    removed). Call inside the same transaction as the page's contribution, so
    a crash loses at most the page in flight.
    """
    if signature is _UNSET:
        signature = live_signature(vault_root, rel_path)
    if signature is None:
        store.seen_delete(conn, rel_path)
    else:
        store.seen_set(conn, rel_path, signature)
    store.pending_remove(conn, rel_path)
    return signature
