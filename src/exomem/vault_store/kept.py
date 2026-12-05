"""A value that this process derives from the store's page paths and keeps between writes.

A create asks whether a file name is taken, and a short-link render lists the pages below the
machinery folders. Each read the whole path index on every call, so the cost grew with the vault.
A `Kept` holds the answer at a single audit point of a single store. A later read moves it by the
pages that the store's audit log names since that point, so a commit by this process or by any
other writer reaches it, and a revision that moves with no page change (a derivation batch) costs
nothing. A store other than the kept store, or a log that cannot name the pages (a migration, a
rollback, more rows than a single read takes), makes the read rebuild.

The values are persistent (`rpds`), so a reader of an older snapshot keeps the answer of its own
point while a newer reader advances the kept value.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Generic, TypeVar

if TYPE_CHECKING:
    from .read import StoreSnapshot

T = TypeVar("T")

#: How many vaults a `Kept` holds. A process serves a single vault; the bound only stops a long-lived host
#: process that opens many vaults from keeping every answer, and a full cache starts over.
VAULT_LIMIT = 8
#: The most changed pages that a single catch-up applies; more costs more than a rebuild saves.
CATCH_UP_LIMIT = 256


@dataclass(frozen=True, slots=True)
class PathDelta:
    """The Markdown page paths that the store now holds among those that changed, and those it no longer holds."""

    added: frozenset[str] = frozenset()
    removed: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class _Entry(Generic[T]):
    store: tuple[str, str]
    point: int
    value: T


def _held(view: StoreSnapshot, paths: frozenset[str]) -> frozenset[str]:
    """The paths of `paths` that the store holds a page at, read from the raw table in a single query."""
    rows = view.connection.execute(
        "SELECT path FROM store_pages WHERE path IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(paths)),),
    )
    return frozenset(path for (path,) in rows)


class Kept(Generic[T]):
    """A kept value for each vault: `build` derives it from a snapshot, and `step` moves it by the pages that changed."""

    def __init__(self, build: Callable[[StoreSnapshot], T], step: Callable[[T, PathDelta], T]) -> None:
        self._build = build
        self._step = step
        self._entries: dict[Path, _Entry[T]] = {}
        self._lock = threading.Lock()

    def at(self, vault_root: Path, view: StoreSnapshot) -> T:
        """The value at `view`'s audit point: the kept value, moved by the pages that changed since it, else a rebuilt value.

        A value that is newer than the kept value replaces it, so a reader of an older snapshot never moves
        the kept value back.
        """
        # Imported here: the views module loads SQLAlchemy, which a CLI start that opens no store must not pay for.
        from ..collection_store.views import store_identity

        root = Path(vault_root)
        identity = store_identity(view.connection)
        store = (identity["store_id"], identity["instance_id"])
        point = view.audit_point()
        with self._lock:
            kept = self._entries.get(root)
        value = None
        if kept is not None and kept.store == store:
            if kept.point == point:
                return kept.value
            if kept.point < point:
                value = self._caught_up(view, kept, point)
        if value is None:
            value = self._build(view)
        with self._lock:
            held = self._entries.get(root)
            if held is None or held.store != store or held.point < point:
                if root not in self._entries and len(self._entries) >= VAULT_LIMIT:
                    self._entries.clear()
                self._entries[root] = _Entry(store, point, value)
        return value

    def _caught_up(self, view: StoreSnapshot, kept: _Entry[T], point: int) -> T | None:
        named = view.pages_changed_since(kept.point, rows=CATCH_UP_LIMIT)
        if named is None or named[0] != point:
            return None
        changed = named[1]
        held = _held(view, changed) if changed else frozenset()
        return self._step(kept.value, PathDelta(added=held, removed=changed - held))
