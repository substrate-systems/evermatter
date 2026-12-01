"""The admitted view: what one request may release, decided once and answered row by row to the governed page views.

OpenSpec join-page-visibility-in-the-store, D5. A request owns one view. It is built on the first governed
statement, from the snapshot that statement reads, and it holds no caller verdict beyond the request: the
request's end closes it, and the next request decides again.

A page's level for the caller comes from, in order:

1. a tombstone, which withholds it for every caller, the unfiltered owner included;
2. no filter, which releases it in full;
3. a withheld caller (blocked policy, unresolved principal, unreadable connector boundary), which gets none;
4. a named exception, which the per-path chain decides before the first governed statement (D4): a page with
   no simple facts, a failed intent, or a page that an active session grant of the caller names;
5. the page's stored scope set, decided once for each distinct set (`egress.scope_set_level`).

A page whose row does not answer (the currency proof, D3) and that is no named exception is absent: its
`scope_set_id` reaches `level` as None and its level is 0.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from .. import access
from . import egress, lifecycle, scope_sets

if TYPE_CHECKING:
    import sqlite3


class AdmittedViewUnbuilt(RuntimeError):
    """A governed statement ran before its view was built, or after its request ended."""


class AdmittedView:
    """One request's admitted view, built lazily on the connection that reads the request's snapshot."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        self._lock = threading.RLock()
        self._built = False
        self._filtering = False
        self._closed_to_all = False
        self._epoch = ""
        self._tombstones: frozenset[str] = frozenset()
        self._basis: egress.ReleaseBasis | None = None
        self._exceptions: dict[str, int] = {}
        self._sets: dict[str, str] = {}
        self._levels: dict[str, int] = {}
        self._indexable = None
        self._excluded: dict[str, bool] = {}

    @classmethod
    def system(cls, root: Path) -> AdmittedView:
        """The view of a background builder: every page at full level, no tombstone and no recall exclusion.

        What a builder builds is caller-independent, so the path that serves it must still filter.
        """
        view = cls(root)
        view._built = True
        return view

    def ensure_built(self, conn: sqlite3.Connection) -> None:
        """Decide the caller's standing and its named exceptions from `conn`'s snapshot, once for the request.

        Built outside any statement: the per-path chain it runs for the exceptions opens its own reads, and
        a failure leaves the view unbuilt, so a governed statement fails and never answers from half a view.
        """
        with self._lock:
            if self._built:
                return
            basis = egress.release_basis(self._root)
            current = scope_sets.current_basis(self._root)
            self._closed_to_all = basis.filtering and (basis.withheld or current is None)
            exceptions: dict[str, int] = {}
            if basis.filtering and not self._closed_to_all:
                wanted = scope_sets.named_exception_paths(conn)
                granted = egress.session_grant_paths(self._root, basis)
                if granted is None:
                    # Grants that cannot be read leave any page possibly named, so the per-path chain decides all.
                    wanted = frozenset(path for (path,) in conn.execute("SELECT path FROM store_pages"))
                else:
                    wanted = wanted | granted
                exceptions = egress.path_levels(self._root, basis, wanted)
            self._basis = basis
            self._filtering = basis.filtering
            self._tombstones = basis.tombstones
            self._epoch = "" if current is None else current.epoch
            self._exceptions = exceptions
            if basis.filtering and not self._closed_to_all:
                # Each set's text is its identity's preimage (`scope_sets._set_id`); sets are deduplicated across pages.
                self._sets = dict(conn.execute("SELECT scope_set_id, scope_ids FROM scope_set"))
            # The access file read once for the request; a fail-closed file excludes every path (`access`).
            self._indexable = access.indexable_filter(self._root)[1]
            self._built = True

    def close(self) -> None:
        """End the request's view: it answers nothing afterwards, and holds nothing."""
        with self._lock:
            self._built = False
            self._basis = None
            self._exceptions = {}
            self._sets = {}
            self._levels = {}
            self._excluded = {}
            self._tombstones = frozenset()
            self._indexable = None

    def require_built(self) -> None:
        if not self._built:
            raise AdmittedViewUnbuilt("the admitted view is not built for this request")

    def epoch(self) -> str:
        """The epoch that the stored rows must carry to answer (D3, check 2); empty when none can."""
        self.require_built()
        return self._epoch

    def level(self, path: str, scope_set_id: str | None) -> int:
        """The release level of the page at `path`, whose answering row names `scope_set_id` (None: no row answers)."""
        self.require_built()
        if self._tombstones and lifecycle.is_tombstoned_in(self._tombstones, path):
            return egress.DISCLOSURE_MIN
        if not self._filtering:
            return egress.LEVEL_FULL
        if self._closed_to_all:
            return egress.DISCLOSURE_MIN
        named = self._exceptions.get(path)
        if named is not None:
            return named
        if scope_set_id is None:
            return egress.DISCLOSURE_MIN
        level = self._levels.get(scope_set_id)
        if level is None:
            with self._lock:
                self.require_built()
                level = self._levels.get(scope_set_id)
                if level is None:
                    # One decision serves every page of the set; a set that holds no text cannot be decided.
                    text = self._sets.get(scope_set_id)
                    level = (
                        egress.DISCLOSURE_MIN if text is None
                        else egress.scope_set_level(self._basis, frozenset(json.loads(text)))
                    )
                    self._levels[scope_set_id] = level
        return level

    def recall_excluded(self, path: str) -> bool:
        """Whether the access file excludes `path` from recall, answered from the file as read for this request."""
        self.require_built()
        if self._indexable is None:
            return False
        excluded = self._excluded.get(path)
        if excluded is None:
            excluded = self._excluded[path] = not self._indexable(path)
        return excluded
